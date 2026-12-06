"""Typed application services for the MCP developer control plane.

These functions are the single application layer behind the ``dev_*`` MCP
tools; the CLI reaches the same underlying services (beads, orchestrator,
run store, delivery) directly. Nothing here re-implements business logic —
it adds typed, bounded contracts and the agent-claim coordination: agent
identity, a bounded lease, reclaim of abandoned claims on the same run and
attempt-identity fencing for stale workers.
"""
from __future__ import annotations

import re
import time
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

# An abandoned claim expires after this window without agent activity;
# another agent may then reclaim the same run (ownership transfer).
CLAIM_LEASE_SECONDS = 1800

# Concurrent claims converge on one run lock; the holder only writes the
# claim, so a short bounded retry resolves the race.
_CLAIM_LOCK_TIMEOUT_SECONDS = 10.0
_CLAIM_LOCK_RETRY_SECONDS = 0.05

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


def _excerpt(value: Any, limit: int = MAX_EXCERPT_CHARS) -> str:
    return str(value or "")[:limit]


def list_ready_tasks(workspace_id: str) -> list[dict[str, Any]]:
    """Bounded ready-task listing for agent discovery."""
    return beads_service.list_ready(
        _project_root(), workspace_id, manifest_path=_manifest_path()
    )


def _claim_view(claim: dict[str, Any] | None, now: float) -> dict[str, Any] | None:
    if not isinstance(claim, dict):
        return None
    claimed_at = float(claim.get("claimed_at", 0.0))
    lease = float(claim.get("lease_seconds", CLAIM_LEASE_SECONDS))
    return {
        "agent_id": claim.get("agent_id"),
        "claimed_at": claimed_at,
        "lease_seconds": lease,
        "expired": now - claimed_at > lease,
    }


def _refresh_claim(directory: Path, run: dict[str, Any], agent_id: str | None) -> None:
    """Record agent activity and extend the claim lease."""
    if agent_id is None:
        return
    _validate_agent(agent_id)
    claim = run.get("claim")
    if isinstance(claim, dict) and claim.get("agent_id") == agent_id:
        claim["claimed_at"] = time.time()
        run["claim"] = claim
        _save(directory, run)


def claim_task(
    task_id: str, workspace_id: str, agent_id: str, worker_image: str,
    check: list[str], *, patch_path: str | None = None, executor: str | None = None,
    spec_change: str | None = None, project_id: str | None = None,
) -> dict[str, Any]:
    """Atomically claim a Beads task for one agent.

    The Beads request key keeps exactly one run per task: competing agents
    converge on the recorded run. A fresh claim owned by another agent is
    reported as such; an abandoned claim (lease expired) is reclaimed on the
    same run — ownership transfers, work is never duplicated.
    """
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    _validate_agent(agent_id)
    if not isinstance(check, list) or not check or any(
        not isinstance(argument, str) or "\0" in argument for argument in check
    ):
        raise ValueError("a verification executable and optional arguments are required")
    project_root = _project_root()
    request = beads_service.ready_request(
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
            status, owner, run_status = _record_claim(run_id, agent_id)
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
        "run_status": run_status,
        "workspace_id": workspace_id,
        "lease_seconds": CLAIM_LEASE_SECONDS,
    }


def _record_claim(run_id: str, agent_id: str) -> tuple[str, str, str]:
    """Record agent activity on the run's claim under its exclusive lock."""
    now = time.time()
    with _locked_run(run_id) as (directory, stored):
        claim = stored.get("claim")
        if not isinstance(claim, dict):
            stored["claim"] = {
                "agent_id": agent_id, "claimed_at": now,
                "lease_seconds": CLAIM_LEASE_SECONDS,
            }
            _save(directory, stored)
            status = "claimed"
            owner = agent_id
        elif claim.get("agent_id") == agent_id:
            claim["claimed_at"] = now
            stored["claim"] = claim
            _save(directory, stored)
            status = "claimed"
            owner = agent_id
        elif now - float(claim.get("claimed_at", 0.0)) <= float(
            claim.get("lease_seconds", CLAIM_LEASE_SECONDS)
        ):
            status = "claimed_by_agent"
            owner = str(claim.get("agent_id"))
        else:
            transferred_from = claim.get("agent_id")
            stored["claim"] = {
                "agent_id": agent_id, "claimed_at": now,
                "lease_seconds": CLAIM_LEASE_SECONDS,
            }
            history = stored.get("claim_history")
            history = list(history) if isinstance(history, list) else []
            history.append({"agent_id": transferred_from, "released_at": now})
            stored["claim_history"] = history[-8:]
            _save(directory, stored)
            status = "reclaimed"
            owner = agent_id
        run_status = stored["status"]
    return status, owner, run_status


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
    target: str, *, agent_id: str | None = None, workspace_id: str | None = None,
) -> dict[str, Any]:
    """Requirements and bounded context for a run or a Beads task."""
    now = time.time()
    if isinstance(target, str) and RUN_ID.fullmatch(target):
        run_id = _validate_run(target)
        run = get_run(run_id)
        if agent_id is not None:
            _validate_agent(agent_id)
            with _locked_run(run_id) as (directory, stored):
                _refresh_claim(directory, stored, agent_id)
                run = stored
        attempts = run.get("attempts") or []
        request = str(run.get("request") or "")
        delivery = run.get("delivery") or {}
        return {
            "kind": "run",
            "run_id": run_id,
            "status": run.get("status"),
            "task_id": run.get("beads_task"),
            "workspace_id": run.get("workspace_id"),
            "workspace_path": run.get("workspace_path"),
            "base_commit": run.get("base_commit"),
            "spec_change": run.get("spec_change"),
            "request_excerpt": request[:MAX_CONTEXT_CHARS],
            "request_truncated": len(request) > MAX_CONTEXT_CHARS,
            "attempts": [_bounded_attempt(item) for item in attempts[-5:]],
            "review": run.get("review"),
            "pull_request": delivery.get("pull_request"),
            "beads_outcome": run.get("beads_outcome"),
            "claim": _claim_view(run.get("claim"), now),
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
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Submit an implementation result and run the verification check."""
    _validate_run(run_id)
    if (patch_path is None) == (executor is None):
        raise ValueError("exactly one of patch_path or executor is required")
    if agent_id is not None:
        _validate_agent(agent_id)
        with _locked_run(run_id) as (directory, stored):
            _refresh_claim(directory, stored, agent_id)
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


def run_results(run_id: str, *, agent_id: str | None = None) -> dict[str, Any]:
    """Execution and review results for one run."""
    _validate_run(run_id)
    run = get_run(run_id)
    if agent_id is not None:
        _validate_agent(agent_id)
        with _locked_run(run_id) as (directory, stored):
            _refresh_claim(directory, stored, agent_id)
            run = stored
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


def resume_work(run_id: str, *, agent_id: str | None = None) -> dict[str, Any]:
    """Resume interrupted work: retry a failed run or recover an in-flight one."""
    _validate_run(run_id)
    run = get_run(run_id)
    if agent_id is not None:
        _validate_agent(agent_id)
        with _locked_run(run_id) as (directory, stored):
            _refresh_claim(directory, stored, agent_id)
    status = run.get("status")
    if status == "failed":
        result = retry_run(run_id)
    elif status in {"awaiting_candidate", "queued", "interrupted", "running"}:
        result = resume_run(run_id, None, None, recover=True)
    else:
        raise ValueError("this run has nothing to resume")
    return {"run_id": run_id, "status": result.get("status")}


def complete_work(run_id: str) -> dict[str, Any]:
    """Close the originating Beads task with the verified run receipt."""
    _validate_run(run_id)
    result = beads_service.complete_run(run_id)
    return {
        "run_id": run_id,
        "status": result.get("status"),
        "beads_outcome": result.get("beads_outcome"),
    }