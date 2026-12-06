"""Typed application services for the MCP developer control plane.

These functions are the single application layer behind the ``dev_*`` MCP
tools; the CLI reaches the same underlying services (beads, orchestrator,
run store, delivery) directly. Nothing here re-implements business logic —
it adds typed, bounded contracts over the native Beads ownership primitives:
the ownership principal is bound to the server process identity, every
claim mints a server-side attempt token that fences stale workers, and agent
activity refreshes the native lease through Beads heartbeats.
"""
from __future__ import annotations

import re
import time
import uuid
from pathlib import Path
from typing import Any

from mcp_lab import beads as beads_service
from mcp_lab import run_store
from mcp_lab.orchestrator import (
    RunBusyError,
    _directory,
    _locked_run,
    _save,
    get_run,
    retry_run,
    resume_run,
    start_run,
)
from mcp_lab.resources import RUN_MEMORY_BYTES, budget_slots, report
from mcp_lab.state import default_state_dir

AGENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
RUN_ID = re.compile(r"[0-9a-f]{32}\Z")
TASK_ID = beads_service.TASK_ID

# Concurrent claims converge on one run lock; the holder only writes the
# ownership fields, so a short bounded retry resolves the race.
_CLAIM_LOCK_TIMEOUT_SECONDS = 10.0
_CLAIM_LOCK_RETRY_SECONDS = 0.05

# The per-process ownership principal; see server_principal().
_PROCESS_PRINCIPAL = f"mcplab-{uuid.uuid4().hex[:16]}"

MAX_CONTEXT_CHARS = 4000
MAX_EXCERPT_CHARS = 512
RECENT_RUN_LIMIT = 10


def _project_root() -> Path:
    from mcp_lab.status import current_project_root

    return current_project_root()


def _manifest_path() -> Path | None:
    candidate = _project_root() / "versions" / "components.lock.json"
    return candidate if candidate.is_file() else None


def _validate_agent(agent_id: str) -> str:
    if not isinstance(agent_id, str) or not AGENT_ID.fullmatch(agent_id):
        raise ValueError("agent_id must be 1-128 letters, digits, dots, underscores, colons or hyphens")
    return agent_id


def _validate_run(run_id: str) -> str:
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise ValueError("use a valid workflow run ID")
    return run_id


def _validate_principal(principal: str | None) -> str | None:
    if principal is None:
        return None
    if not isinstance(principal, str) or not AGENT_ID.fullmatch(principal):
        raise ValueError("the session principal must be 1-128 letters, digits, dots, underscores, colons or hyphens")
    return principal


def _excerpt(value: Any, limit: int = MAX_EXCERPT_CHARS) -> str:
    return str(value or "")[:limit]


def server_principal() -> str:
    """The ownership principal of this MCP Lab server process.

    The MCP SDK exposes no transport session id on stdio, and in the stdio
    deployment the server process *is* the authorized client channel (one
    tunnel child process per connection), so the process identity is the
    honest bound: the client never chooses it, every call of the process
    shares it, and a restart changes it — ownership then survives only
    within the native lease window.
    """
    return _PROCESS_PRINCIPAL


def list_ready_tasks(workspace_id: str) -> list[dict[str, Any]]:
    """Bounded ready-task listing for agent discovery."""
    return beads_service.list_ready(
        _project_root(), workspace_id, manifest_path=_manifest_path()
    )


def _ownership_view(run: dict[str, Any], principal: str | None) -> dict[str, Any] | None:
    """Bounded view of the run's native Beads ownership."""
    owner = run.get("beads_principal")
    if not isinstance(owner, str):
        return None
    return {
        "agent_id": owner,
        "label": run.get("beads_label"),
        "attempt_id": run.get("beads_attempt"),
        "current": principal is not None and principal == owner,
    }


def _heartbeat(run: dict[str, Any], principal: str | None) -> bool | None:
    """Refresh the native lease for the owning session; None when not applicable."""
    owner = run.get("beads_principal")
    task_id = run.get("beads_task")
    if principal is None or not isinstance(owner, str) or not isinstance(task_id, str):
        return None
    if principal != owner:
        return None
    return beads_service.heartbeat(
        _project_root(), str(run.get("workspace_id")), task_id, principal,
        manifest_path=_manifest_path(),
    )


def _fence_attempt(run: dict[str, Any], attempt_id: str | None) -> None:
    """Reject a submission whose attempt token is no longer current."""
    if attempt_id is None:
        return
    current = run.get("beads_attempt")
    if isinstance(current, str) and current != attempt_id:
        raise ValueError("the attempt is no longer current; re-claim the task")


def claim_task(
    task_id: str, workspace_id: str, principal: str, worker_image: str,
    check: list[str], *, agent_id: str | None = None, patch_path: str | None = None,
    executor: str | None = None, spec_change: str | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Atomically claim a Beads task for one session principal.

    Ownership is held by the native Beads claim: concurrent claimants
    converge on one owner, an abandoned ownership expires with the native
    lease and is reclaimed on the next attempt, and the SQLite run is the
    idempotent execution record — never a second ownership authority. Each
    successful claim mints a fresh attempt token that fences stale workers,
    including the same session reclaiming the same task.
    """
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    _validate_principal(principal)
    if agent_id is not None:
        _validate_agent(agent_id)
    if not isinstance(check, list) or not check or any(
        not isinstance(argument, str) or "\0" in argument for argument in check
    ):
        raise ValueError("a verification executable and optional arguments are required")
    project_root = _project_root()
    ownership = beads_service.claim(
        project_root, workspace_id, task_id, principal, manifest_path=_manifest_path()
    )
    request = beads_service.owned_request(
        project_root, workspace_id, task_id, manifest_path=_manifest_path()
    )
    run = start_run(
        workspace_id, request, check, project_id=project_id, worker_image=worker_image,
        queue=True, patch=Path(patch_path) if patch_path else None, executor=executor,
        beads_task=task_id, spec_change=spec_change,
        beads_root=project_root, beads_manifest=_manifest_path(),
    )
    run_id = run["id"]
    deadline = time.monotonic() + _CLAIM_LOCK_TIMEOUT_SECONDS
    while True:
        try:
            status, owner, run_status, attempt_id = _record_ownership(
                run_id, principal, agent_id, ownership["status"], ownership["owner"],
            )
            break
        except RunBusyError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_CLAIM_LOCK_RETRY_SECONDS)
    return {
        "status": status,
        "run_id": run_id,
        "task_id": task_id,
        "agent_id": owner,
        "attempt_id": attempt_id,
        "run_status": run_status,
        "workspace_id": workspace_id,
    }


def _record_ownership(
    run_id: str, principal: str, agent_id: str | None,
    status: str, owner: str,
) -> tuple[str, str, str, str | None]:
    """Persist the native ownership on the run under its exclusive lock."""
    with _locked_run(run_id) as (directory, stored):
        if status in {"claimed", "reclaimed"}:
            stored["beads_principal"] = principal
            stored["beads_attempt"] = uuid.uuid4().hex
            if agent_id is not None:
                stored["beads_label"] = agent_id
            _save(directory, stored)
        run_status = stored["status"]
    attempt = stored.get("beads_attempt")
    return status, owner, run_status, attempt if isinstance(attempt, str) else None


def _bounded_attempt(attempt: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": attempt.get("id"),
        "status": attempt.get("status"),
        "check_exit_code": attempt.get("check_exit_code"),
        "verified_tree": attempt.get("verified_tree"),
        "error": _excerpt(attempt.get("error")),
    }


def _check_excerpt(run_id: str, run: dict[str, Any]) -> str:
    attempts = run.get("attempts") or []
    if not attempts:
        return ""
    attempt = attempts[-1]
    directory = attempt.get("directory")
    if not isinstance(directory, str):
        return ""
    for name in ("check.stderr.txt", "check.stdout.txt"):
        path = Path(directory) / name
        try:
            if path.is_file() and not path.is_symlink():
                excerpt = path.read_text(encoding="utf-8", errors="replace")[:MAX_EXCERPT_CHARS]
                if excerpt:
                    return excerpt
        except OSError:
            continue
    return ""


def run_context(
    target: str, *, principal: str | None = None, agent_id: str | None = None,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Requirements and bounded context for a run or a Beads task."""
    _validate_principal(principal)
    if isinstance(target, str) and RUN_ID.fullmatch(target):
        run_id = _validate_run(target)
        run = get_run(run_id)
        ownership_current = _heartbeat(run, principal)
        return {
            "kind": "run",
            "run_id": run_id,
            "status": run.get("status"),
            "task_id": run.get("beads_task"),
            "workspace_id": run.get("workspace_id"),
            "workspace_path": run.get("workspace_path"),
            "base_commit": run.get("base_commit"),
            "spec_change": run.get("spec_change"),
            "request_excerpt": str(run.get("request") or "")[:MAX_CONTEXT_CHARS],
            "request_truncated": len(str(run.get("request") or "")) > MAX_CONTEXT_CHARS,
            "attempts": [_bounded_attempt(item) for item in (run.get("attempts") or [])[-5:]],
            "review": run.get("review"),
            "pull_request": (run.get("delivery") or {}).get("pull_request"),
            "beads_outcome": run.get("beads_outcome"),
            "ownership": _ownership_view(run, principal),
            "ownership_current": ownership_current,
            "check_excerpt": _check_excerpt(run_id, run),
        }
    if isinstance(target, str) and TASK_ID.fullmatch(target):
        if not isinstance(workspace_id, str) or not workspace_id:
            raise ValueError("a Beads task context needs the workspace_id of its workspace")
        view = beads_service.inspect_task(
            _project_root(), workspace_id, target, manifest_path=_manifest_path()
        )
        task = view.get("task") or {}
        return {"kind": "task", "task": task, "run": view.get("run")}
    raise ValueError("target must be a workflow run ID or a Beads task ID")


def submit_result(
    run_id: str, *, patch_path: str | None = None, executor: str | None = None,
    principal: str | None = None, agent_id: str | None = None,
    attempt_id: str | None = None,
) -> dict[str, Any]:
    """Submit an implementation result and run the verification check.

    A superseded attempt token is rejected rather than merged, and a session
    that no longer holds the native ownership cannot submit.
    """
    _validate_run(run_id)
    _validate_principal(principal)
    if (patch_path is None) == (executor is None):
        raise ValueError("exactly one of patch_path or executor is required")
    run = get_run(run_id)
    _fence_attempt(run, attempt_id)
    owner = run.get("beads_principal")
    if isinstance(owner, str) and principal is not None and principal != owner:
        raise ValueError("the task ownership belongs to another session")
    if _heartbeat(run, principal) is False:
        raise ValueError("the task ownership was transferred; re-claim it")
    result = resume_run(
        run_id, Path(patch_path) if patch_path else None, executor
    )
    attempts = result.get("attempts") or []
    return {
        "run_id": run_id,
        "status": result.get("status"),
        "attempt": _bounded_attempt(attempts[-1]) if attempts else None,
        "verified_tree": attempts[-1].get("verified_tree") if attempts else None,
    }


def run_results(
    run_id: str, *, principal: str | None = None, agent_id: str | None = None,
    attempt_id: str | None = None,
) -> dict[str, Any]:
    """Execution and review results for one run."""
    _validate_run(run_id)
    _validate_principal(principal)
    run = get_run(run_id)
    _fence_attempt(run, attempt_id)
    ownership_current = _heartbeat(run, principal)
    attempts = run.get("attempts") or []
    review = run.get("review") or {}
    delivery = run.get("delivery") or {}
    return {
        "run_id": run_id,
        "status": run.get("status"),
        "task_id": run.get("beads_task"),
        "attempts": [_bounded_attempt(item) for item in attempts[-5:]],
        "review_decision": review.get("decision"),
        "review_verified_tree": review.get("verified_tree"),
        "pull_request": delivery.get("pull_request"),
        "beads_outcome": run.get("beads_outcome"),
        "ownership": _ownership_view(run, principal),
        "ownership_current": ownership_current,
        "check_excerpt": _check_excerpt(run_id, run),
    }


def queue_view() -> dict[str, Any]:
    """Queue depth, active workers, capacity and recent runs."""
    counts: dict[str, int] = {}
    with run_store._database() as database:
        for status, total in database.execute(
            "SELECT status, COUNT(*) FROM workflow_runs GROUP BY status"
        ):
            counts[status] = total
    try:
        capacity = budget_slots(report(default_state_dir()), RUN_MEMORY_BYTES)
    except (OSError, ValueError):
        capacity = 1
    return {
        "counts": counts,
        "queued": counts.get("queued", 0),
        "running": counts.get("running", 0),
        "worker_capacity": capacity,
        "recent_runs": run_store.recent_runs(RECENT_RUN_LIMIT),
    }


def resume_work(
    run_id: str, *, principal: str | None = None, agent_id: str | None = None,
    attempt_id: str | None = None,
) -> dict[str, Any]:
    """Resume interrupted work: retry a failed run or recover an in-flight one."""
    _validate_run(run_id)
    _validate_principal(principal)
    run = get_run(run_id)
    _fence_attempt(run, attempt_id)
    owner = run.get("beads_principal")
    if isinstance(owner, str) and principal is not None and principal != owner:
        raise ValueError("the task ownership belongs to another session")
    if _heartbeat(run, principal) is False:
        raise ValueError("the task ownership was transferred; re-claim it")
    status = run.get("status")
    if status == "failed":
        result = retry_run(run_id)
    elif status in {"awaiting_candidate", "queued", "interrupted", "running"}:
        result = resume_run(run_id, None, None, recover=True)
    else:
        raise ValueError("this run has nothing to resume")
    return {"run_id": run_id, "status": result.get("status")}


def complete_work(run_id: str, *, principal: str | None = None) -> dict[str, Any]:
    """Close the originating Beads task with the verified run receipt.

    Completion is refused for a session that no longer holds the native
    ownership of the task, so exactly one owner ever records the outcome.
    """
    _validate_run(run_id)
    _validate_principal(principal)
    run = get_run(run_id)
    owner = run.get("beads_principal")
    task_id = run.get("beads_task")
    if isinstance(owner, str) and isinstance(task_id, str):
        if principal is not None and principal != owner:
            raise ValueError("the task ownership belongs to another session")
        current = beads_service.owner_of(
            _project_root(), str(run.get("workspace_id")), task_id,
            manifest_path=_manifest_path(),
        )
        if current is not None and current != owner:
            raise ValueError("the task ownership was transferred; the current owner completes it")
    result = beads_service.complete_run(run_id)
    return {
        "run_id": run_id,
        "status": result.get("status"),
        "beads_outcome": result.get("beads_outcome"),
    }