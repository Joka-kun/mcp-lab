"""Typed application services for the MCP developer control plane.

These functions are the single application layer behind the ``dev_*`` MCP
tools; the CLI reaches the same underlying services (beads, orchestrator,
run store, delivery) directly and remains the explicitly authorized
operator path. Nothing here re-implements business logic — it adds typed,
bounded contracts over the native Beads ownership primitives: the ownership
principal is bound to the authorized channel or logical session, every claim mints a
server-side attempt token that is mandatory for agent state changes, and
the token is verified under the same lock as the mutation it authorises.
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import re
import stat
import secrets
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from mcp_lab import beads as beads_service
from mcp_lab import projects as projects_service
from mcp_lab import run_store
from mcp_lab.language_workers import language_profiles
from mcp_lab.orchestrator import (
    RunBusyError,
    _MAX_ATTEMPTS,
    _locked_run,
    _read_patch,
    _stage_checkpoint,
    _save,
    get_run,
    retry_run,
    resume_run,
    start_run,
    _workflow_executable,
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
_CLAIM_GUARD = threading.Lock()
_CLAIMS_IN_FLIGHT: set[tuple[str, str, str]] = set()

# The per-process ownership principal; see server_principal().
_PROCESS_PRINCIPAL = f"mcplab-{uuid.uuid4().hex[:16]}"
_SESSION_KEY = secrets.token_bytes(32)
_SESSION_PRINCIPAL: ContextVar[str | None] = ContextVar("mcp_lab_session_principal", default=None)
_SESSION_TOKEN = re.compile(r"[0-9a-f]{32}\.[0-9a-f]{64}\Z")

MAX_CONTEXT_CHARS = 4000
MAX_EXCERPT_CHARS = 512
_CHECK_TAIL_BYTES = 16_384
_MAX_FAILURE_IDENTIFIERS = 3
_MAX_IDENTIFIER_CHARS = 128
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


def _session_signature(nonce: str) -> str:
    return hmac.digest(_SESSION_KEY, nonce.encode("ascii"), "sha256").hex()


def open_agent_session() -> dict[str, str]:
    """Mint a process-bound bearer capability, not a client-selected identity."""
    nonce = secrets.token_hex(16)
    return {
        "session_id": f"mcplab-session-{nonce}",
        "session_token": f"{nonce}.{_session_signature(nonce)}",
    }


@contextmanager
def session_scope(session_token: str | None):
    """Select an authenticated logical principal for one call, then reset it.

    Legacy calls retain the process principal. Restart invalidates issued
    capabilities; native Beads lease recovery remains unchanged.
    """
    principal = None
    if session_token is not None:
        if not isinstance(session_token, str) or not _SESSION_TOKEN.fullmatch(session_token):
            raise ValueError("invalid or expired logical session capability")
        nonce, signature = session_token.split(".")
        if not hmac.compare_digest(signature, _session_signature(nonce)):
            raise ValueError("invalid or expired logical session capability")
        principal = f"mcplab-session-{nonce}"
    scope = _SESSION_PRINCIPAL.set(principal)
    try:
        yield
    finally:
        _SESSION_PRINCIPAL.reset(scope)


def server_principal() -> str:
    """The authenticated logical principal, or legacy authorized channel."""
    return _SESSION_PRINCIPAL.get() or _PROCESS_PRINCIPAL


def list_ready_tasks(workspace_id: str) -> list[dict[str, Any]]:
    """Bounded ready-task listing for agent discovery."""
    return beads_service.list_ready(
        _project_root(), workspace_id, manifest_path=_manifest_path()
    )


def search_tasks(
    workspace_id: str, query: str = "", *, limit: int = 20, offset: int = 0, brief: bool = False,
) -> list[dict[str, Any]]:
    """Search native Beads and attach their existing run IDs and statuses."""
    tasks = beads_service.search_tasks(
        _project_root(), workspace_id, query, limit=limit, offset=offset, brief=brief,
        manifest_path=_manifest_path(),
    )
    runs = run_store.task_run_statuses(workspace_id, [task["id"] for task in tasks])
    return [dict(task, run=runs[task["id"]]) if task["id"] in runs else task for task in tasks]


def create_task(
    workspace_id: str,
    title: str,
    description: str,
    *,
    idempotency_key: str,
    priority: int = 2,
    issue_type: str = "task",
) -> dict[str, Any]:
    """Create an idempotent native Beads task as the current server principal."""
    return beads_service.create_task(
        _project_root(), workspace_id, server_principal(), title, description,
        idempotency_key=idempotency_key, priority=priority, issue_type=issue_type,
        manifest_path=_manifest_path(),
    )


def update_task(
    workspace_id: str,
    task_id: str,
    *,
    expected_status: str,
    expected_assignee: str,
    status: str | None = None,
    priority: int | None = None,
    title: str | None = None,
    description: str | None = None,
    expected_description_sha256: str | None = None,
    append_notes: str | None = None,
    expected_notes_sha256: str | None = None,
) -> dict[str, Any]:
    """CAS-update native Beads task fields without bypassing verified completion."""
    if status == "in_progress" and expected_status != status:
        raise ValueError("use dev_claim to start work; a status update creates neither an owner nor a run")
    if expected_status == "in_progress" and status not in (None, expected_status) and expected_assignee:
        raise ValueError("only the current owner can release claimed work with dev_handoff")
    return beads_service.update_task(
        _project_root(), workspace_id, task_id, server_principal(),
        expected_status=expected_status, expected_assignee=expected_assignee,
        status=status, priority=priority, title=title, description=description,
        expected_description_sha256=expected_description_sha256,
        append_notes=append_notes, expected_notes_sha256=expected_notes_sha256,
        manifest_path=_manifest_path(),
    )


def close_task(
    workspace_id: str,
    task_id: str,
    *,
    reason: str,
    expected_status: str,
    expected_assignee: str,
) -> dict[str, Any]:
    """CAS-close an ordinary (run-less) Beads task with bounded evidence."""
    return beads_service.close_task(
        _project_root(), workspace_id, task_id, server_principal(),
        reason=reason, expected_status=expected_status,
        expected_assignee=expected_assignee, manifest_path=_manifest_path(),
    )


def set_task_dependency(
    workspace_id: str,
    task_id: str,
    depends_on: str,
    *,
    operation: str = "add",
    dependency_type: str = "blocks",
) -> dict[str, Any]:
    """Create/remove a native Beads dependency with upstream cycle checking."""
    return beads_service.set_dependency(
        _project_root(), workspace_id, task_id, depends_on, server_principal(),
        operation=operation, dependency_type=dependency_type,
        manifest_path=_manifest_path(),
    )


def _ownership_view(run: dict[str, Any], principal: str | None) -> dict[str, Any] | None:
    """Bounded ownership view; the attempt token is never disclosed here."""
    owner = run.get("beads_principal")
    if not isinstance(owner, str):
        return None
    return {
        "agent_id": owner,
        "label": run.get("beads_label"),
        "current": principal is not None and principal == owner,
    }


def _require_attempt(run: dict[str, Any], attempt_id: str | None, principal: str | None) -> str:
    """The current attempt token is mandatory for agent state changes.

    A missing or superseded token is an explicit failure, never an implicit
    bypass: the operator CLI path remains the separately authorized route.
    """
    current = run.get("beads_attempt")
    if not isinstance(current, str) or not current:
        raise ValueError("the run carries no ownership token; claim its task first")
    if not isinstance(attempt_id, str) or not attempt_id:
        raise ValueError("the current attempt token is required for this operation")
    if attempt_id != current:
        raise ValueError("the attempt is no longer current; re-claim the task")
    owner = run.get("beads_principal")
    if principal is not None and isinstance(owner, str) and principal != owner:
        raise ValueError("the task ownership belongs to another session")
    return current


_TEST_PROFILE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
_TEST_PROFILE_KEYS = {"worker_image", "check"}
_TEST_PROFILE_OPTIONAL_KEYS = {"memory_bytes", "cpus", "timeout_seconds"}


def _load_test_profiles() -> tuple[str | None, dict[str, dict[str, Any]]]:
    """Load operator-owned worker/test profiles; model input never defines argv or image."""
    raw = os.environ.get("MCP_LAB_TEST_PROFILES_JSON", "")
    if not raw or len(raw) > 32_768:
        raise ValueError("MCP_LAB_TEST_PROFILES_JSON must define bounded operator-approved profiles")
    try:
        values = json.loads(raw)
    except ValueError as exc:
        raise ValueError("MCP_LAB_TEST_PROFILES_JSON is not valid JSON") from exc
    if not isinstance(values, dict) or not values:
        raise ValueError("MCP_LAB_TEST_PROFILES_JSON must be a non-empty profile object")
    additions = language_profiles()
    if values.keys() & additions.keys():
        raise ValueError("language worker profiles conflict with MCP_LAB_TEST_PROFILES_JSON")
    values.update(additions)
    profiles: dict[str, dict[str, Any]] = {}
    for profile_id, item in values.items():
        if not isinstance(profile_id, str) or not _TEST_PROFILE_ID.fullmatch(profile_id):
            raise ValueError("test profile IDs must be lowercase kebab-case")
        if (
            not isinstance(item, dict)
            or not _TEST_PROFILE_KEYS <= set(item)
            or set(item) - _TEST_PROFILE_KEYS - _TEST_PROFILE_OPTIONAL_KEYS
        ):
            raise ValueError(
                f"test profile {profile_id} must contain only worker_image and check"
                " plus optional memory_bytes, cpus and timeout_seconds"
            )
        memory_bytes = item.get("memory_bytes")
        if "memory_bytes" in item and (
            not isinstance(memory_bytes, int) or isinstance(memory_bytes, bool) or memory_bytes <= 0
        ):
            raise ValueError(f"test profile {profile_id} memory_bytes must be a positive integer")
        cpus = item.get("cpus")
        if "cpus" in item and (
            not isinstance(cpus, (int, float)) or isinstance(cpus, bool)
            or not 0 < cpus < float("inf")
        ):
            raise ValueError(f"test profile {profile_id} cpus must be a positive finite number")
        timeout = item.get("timeout_seconds")
        if "timeout_seconds" in item and (
            type(timeout) is not int or not 1 <= timeout <= 3600
        ):
            raise ValueError(f"test profile {profile_id} timeout_seconds must be an integer in 1..3600")
        worker_image = item.get("worker_image")
        check = item.get("check")
        if (
            not isinstance(worker_image, str)
            or not worker_image
            or len(worker_image) > 255
            or worker_image != worker_image.strip()
            or any(ord(char) < 32 for char in worker_image)
        ):
            raise ValueError(f"test profile {profile_id} has an invalid worker image")
        if (
            not isinstance(check, list)
            or not 1 <= len(check) <= 32
            or any(
                not isinstance(argument, str)
                or not argument
                or len(argument) > 4096
                or any(ord(char) < 32 for char in argument)
                for argument in check
            )
        ):
            raise ValueError(f"test profile {profile_id} has an invalid check argv")
        _workflow_executable(check[0], worker_image)
        profiles[profile_id] = {"worker_image": worker_image, "check": list(check)}
        if "memory_bytes" in item:
            profiles[profile_id]["memory_bytes"] = memory_bytes
        if "cpus" in item:
            profiles[profile_id]["cpus"] = cpus
        if "timeout_seconds" in item:
            profiles[profile_id]["timeout_seconds"] = timeout
    default_id = os.environ.get("MCP_LAB_DEFAULT_TEST_PROFILE") or None
    if default_id is not None and (
        not _TEST_PROFILE_ID.fullmatch(default_id) or default_id not in profiles
    ):
        raise ValueError("MCP_LAB_DEFAULT_TEST_PROFILE must name a configured profile")
    return default_id, profiles


@lru_cache(maxsize=64)
def _workspace_profile_default_cached(
    raw: str,
    workspace_id: str | None,
    default_id: str | None,
    allowed_profiles: frozenset[str],
) -> str | None:
    try:
        values = json.loads(raw)
    except ValueError as exc:
        raise ValueError("workspace test profile map must be valid JSON") from exc
    if not isinstance(values, dict):
        raise ValueError("workspace test profile map must be an object")
    for workspace_key, selected in values.items():
        try:
            canonical = str(uuid.UUID(workspace_key))
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValueError("workspace test profile map requires canonical workspace IDs") from exc
        if (
            workspace_key != canonical
            or not isinstance(selected, str)
            or selected not in allowed_profiles
        ):
            raise ValueError("workspace test profile map must name approved profiles by canonical workspace ID")
    return values.get(workspace_id, default_id)


def _workspace_profile_default(
    workspace_id: str | None,
    default_id: str | None,
    profiles: dict[str, dict[str, Any]],
) -> str | None:
    """Optional operator-owned workspace defaults; never infer commands from a repo."""
    raw = os.environ.get("MCP_LAB_WORKSPACE_TEST_PROFILES_JSON", "")
    if not raw:
        return default_id
    if len(raw) > 32768:
        raise ValueError("workspace test profile map exceeds its configuration limit")
    return _workspace_profile_default_cached(
        raw, workspace_id, default_id, frozenset(profiles)
    )


def list_test_profiles(workspace_id: str | None = None) -> dict[str, Any]:
    """List safe profile identifiers without disclosing operator execution configuration."""
    default_id, profiles = _load_test_profiles()
    default_id = _workspace_profile_default(workspace_id, default_id, profiles)
    return {
        "default_profile_id": default_id,
        "profiles": [
            {"id": profile_id, "default": profile_id == default_id}
            for profile_id in sorted(profiles)
        ],
    }


def resolve_test_profile(profile_id: str | None = None, *, workspace_id: str | None = None) -> dict[str, Any]:
    """Resolve one named operator profile; no worker image or command comes from model input."""
    default_id, profiles = _load_test_profiles()
    default_id = _workspace_profile_default(workspace_id, default_id, profiles)
    selected = profile_id if profile_id is not None else default_id
    if not isinstance(selected, str) or not _TEST_PROFILE_ID.fullmatch(selected):
        raise ValueError("select a configured test profile or set MCP_LAB_DEFAULT_TEST_PROFILE")
    profile = profiles.get(selected)
    if profile is None:
        raise ValueError("test profile is not in the operator-approved allowlist")
    return {"id": selected, **profile}


def resolve_claim_profile(task_id: str, workspace_id: str,
                          profile_id: str | None = None) -> dict[str, Any]:
    """Reclaim only an execution identity still authorized by operator configuration."""
    existing = run_store.find_submission(workspace_id, f"beads:{task_id}")
    if existing is None:
        return resolve_test_profile(profile_id, workspace_id=workspace_id)
    _, profiles = _load_test_profiles()
    _workspace_profile_default(workspace_id, None, profiles)

    def matches(profile: dict[str, Any]) -> bool:
        return (
            profile["worker_image"] == existing.get("worker_image")
            and profile["check"] == existing.get("check")
            and profile.get("memory_bytes") == existing.get("resource_memory_bytes")
            and profile.get("cpus") == existing.get("resource_cpus")
            and profile.get("timeout_seconds") == existing.get("resource_timeout_seconds")
        )

    if profile_id is not None:
        if not isinstance(profile_id, str) or not _TEST_PROFILE_ID.fullmatch(profile_id):
            raise ValueError("select a configured test profile or set MCP_LAB_DEFAULT_TEST_PROFILE")
        profile = profiles.get(profile_id)
        if profile is None:
            raise ValueError("test profile is not in the operator-approved allowlist")
        profile = {"id": profile_id, **profile}
        if matches(profile):
            return profile
    else:
        for name, profile in sorted(profiles.items()):
            if matches(profile):
                return {"id": name, **profile}
    raise ValueError("original run profile is no longer authorized or explicit profile conflicts")


def _require_unfinished(run: dict[str, Any]) -> None:
    if run.get("beads_outcome") or run["status"] == "cancelled":
        raise ValueError("task run is finished or cancelled; inspect dev_results")


@contextmanager
def _admit_claim(project_root: Path, workspace_id: str, task_id: str, principal: str, allow_same_owner: bool):
    # Session capabilities are process-bound. Fence simultaneous retries by
    # the same principal so cleanup cannot undo another successful claim.
    # Legacy shared channels already reject same-owner retries in Beads.
    key = (workspace_id, task_id, principal)
    if allow_same_owner:
        with _CLAIM_GUARD:
            if key in _CLAIMS_IN_FLIGHT:
                raise RunBusyError("dev_claim already in progress for this session; check dev_context")
            _CLAIMS_IN_FLIGHT.add(key)
    try:
        ownership = beads_service.claim(
            project_root, workspace_id, task_id, principal, manifest_path=_manifest_path(),
            allow_same_owner=allow_same_owner,
        )
        try:
            yield ownership
        except Exception as error:
            # A failed response can follow a committed submission. Never
            # unclaim that run or a lease which predated this request.
            if ownership.get("fresh"):
                try:
                    beads_service.release(project_root, workspace_id, task_id, principal,
                                          manifest_path=_manifest_path(), only_if_unbound=True)
                except Exception:
                    error.add_note("Could not confirm lease release; inspect dev_context before retrying dev_claim.")
            raise
    finally:
        if allow_same_owner:
            with _CLAIM_GUARD:
                _CLAIMS_IN_FLIGHT.remove(key)


def claim_task(
    task_id: str, workspace_id: str, principal: str, worker_image: str,
    check: list[str], *, agent_id: str | None = None, patch_path: str | None = None,
    executor: str | None = None, spec_change: str | None = None,
    project_id: str | None = None,
    memory_bytes: int | None = None,
    cpus: float | None = None,
    timeout_seconds: int | None = None,
    mcp_workflow: dict[str, Any] | None = None,
    allow_same_owner: bool = True,
) -> dict[str, Any]:
    """Atomically claim a Beads task for one session principal.

    Ownership is held by the native Beads claim: concurrent claimants
    converge on one owner, an abandoned ownership expires with the native
    lease and is reclaimed on the next attempt, and the SQLite run is the
    idempotent execution record — never a second ownership authority. A
    losing claimant neither creates nor mutates the execution record; it
    receives the recorded run (when one exists) and the current owner.

    A claim with a patch or executor queues the run for the coordinator.
    A claim without inputs supports an external agent: the run waits in
    ``awaiting_candidate`` until the agent submits its result.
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
    # Resolve and validate the submission identity before claiming native
    # Beads ownership. A reclaimed task must keep its original execution
    # identity rather than inheriting changed operator configuration.
    existing = run_store.find_submission(workspace_id, f"beads:{task_id}")
    if existing is not None:
        _require_unfinished(existing)
        previous_project = existing.get("project_id")
        if project_id is not None and project_id != previous_project:
            raise ValueError("explicit project conflicts with the existing task submission")
        selected_project = previous_project
        memory_bytes = existing.get("resource_memory_bytes")
        cpus = existing.get("resource_cpus")
        timeout_seconds = existing.get("resource_timeout_seconds")
        previous_spec = existing.get("spec_change")
        if spec_change is not None and spec_change != previous_spec:
            raise ValueError("explicit OpenSpec change conflicts with the existing task submission")
        spec_change = previous_spec
    else:
        if memory_bytes is not None and (
            not isinstance(memory_bytes, int) or isinstance(memory_bytes, bool) or memory_bytes <= 0
        ):
            raise ValueError("memory_bytes must be a positive integer")
        if cpus is not None and (
            not isinstance(cpus, (int, float)) or isinstance(cpus, bool)
            or not 0 < cpus < float("inf")
        ):
            raise ValueError("cpus must be a positive finite number")
        if project_id is None:
            candidates = projects_service.projects_for_workspace(workspace_id)
            if len(candidates) > 1:
                raise ValueError("workspace has multiple registered projects; select project_id explicitly")
            selected_project = candidates[0].id if candidates else None
        else:
            selected = projects_service.get_project(project_id)
            if selected.workspace_id != workspace_id:
                raise ValueError("project belongs to a different workspace")
            selected_project = selected.id
    if timeout_seconds is not None and (type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 3600):
        raise ValueError("timeout_seconds must be an integer in 1..3600")
    project_root = _project_root()
    with _admit_claim(project_root, workspace_id, task_id, principal, allow_same_owner) as ownership:
        if ownership["status"] == "claimed_by_agent":
            # Losing claimants neither start a run nor receive an attempt.
            record = run_store.find_submission(workspace_id, f"beads:{task_id}")
            return {
                "status": "claimed_by_agent",
                "run_id": record["id"] if record else None,
                "task_id": task_id,
                "agent_id": ownership["owner"],
                "lease_expires_at": ownership.get("lease_expires_at"),
                "attempt_id": None,
                "run_status": record["status"] if record else None,
                "workspace_id": workspace_id,
                "handoff": {"tool": "dev_context"},
            }
        request = beads_service.owned_request(
            project_root, workspace_id, task_id, manifest_path=_manifest_path()
        )
        run = start_run(
            workspace_id, request, check, project_id=selected_project, worker_image=worker_image,
            resource_memory_bytes=memory_bytes, resource_cpus=cpus,
            resource_timeout_seconds=timeout_seconds,
            queue=patch_path is not None or executor is not None,
            patch=Path(patch_path) if patch_path else None, executor=executor,
            beads_task=task_id, spec_change=spec_change,
            beads_root=project_root, beads_manifest=_manifest_path(),
            mcp_workflow=mcp_workflow,
        )
        run_id = run["id"]
        deadline = time.monotonic() + _CLAIM_LOCK_TIMEOUT_SECONDS
        while True:
            try:
                stored, checkpoint = _record_ownership(run_id, principal, agent_id)
                break
            except RunBusyError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(_CLAIM_LOCK_RETRY_SECONDS)
        return {
            "status": ownership["status"],
            "run_id": run_id,
            "task_id": task_id,
            "agent_id": ownership["owner"],
            **({"checkpoint": checkpoint} if checkpoint else {}),
            "attempt_id": stored["beads_attempt"],
            "run_status": stored["status"],
            "handoff": {**_handoff(stored, principal), "base_commit": stored["base_commit"]},
            "workspace_id": workspace_id,
        }


def _record_ownership(
    run_id: str, principal: str, agent_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Persist the native ownership on the run under its exclusive lock."""
    with _locked_run(run_id) as (directory, stored):
        _require_unfinished(stored)
        _require_native_owner(stored, principal)
        previous_principal = stored.get("beads_principal")
        stored["beads_principal"] = principal
        stored["beads_attempt"] = uuid.uuid4().hex
        if agent_id is not None:
            stored["beads_label"] = agent_id
        elif previous_principal != principal:
            stored.pop("beads_label", None)
        _save(directory, stored)
        checkpoint = None
        if stored.get("checkpoint"):
            try:
                checkpoint = _checkpoint_page(directory, stored, 0, None)
            except (OSError, ValueError):
                # Ownership is already committed. Never lose its token on a damaged draft.
                checkpoint = {"revision": stored["checkpoint"]["revision"], "error": "draft_unavailable"}
    return stored, checkpoint


def _bounded_attempt(attempt: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": attempt.get("id"),
        **({"base_commit": attempt["base_commit"]} if "base_commit" in attempt else {}),
        "status": attempt.get("status"),
        "check_exit_code": attempt.get("check_exit_code"),
        "verified_tree": attempt.get("verified_tree"),
        "error": _excerpt(attempt.get("error")),
    }


_UNITTEST_COUNTS = re.compile(
    r"^FAILED \((([a-z ]+=[0-9]{1,6})(?:, [a-z ]+=[0-9]{1,6})*)\)$",
    re.MULTILINE,
)
_UNITTEST_FAILURE = re.compile(
    r"^(?:FAIL|ERROR):\s+[^\n]*?\(([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+)\)\s*$",
    re.ASCII | re.MULTILINE,
)


def _unittest_failure_summary(code: int, tail: str) -> str | None:
    reasons = {
        "MCP_LAB_CHECK_DISCOVERY_FAILED": "test discovery failed; select a matching operator-approved profile",
        "MCP_LAB_CHECK_NO_TESTS": "no tests discovered",
        "MCP_LAB_CHECK_ALL_SKIPPED": "all tests skipped",
        "MCP_LAB_CHECK_NO_SUCCESSFUL_TESTS": "no successful tests",
    }
    for line in tail.splitlines():
        if line in reasons:
            return f"Check failed (exit code {code}): {reasons[line]}."
    counts = _UNITTEST_COUNTS.search(tail)
    if counts is None:
        return None
    fields = dict(field.split("=", 1) for field in counts[1].split(", "))
    failures, errors = (int(fields.get(name, "0")) for name in ("failures", "errors"))
    if not failures and not errors:
        return None
    result = f"Check failed (exit code {code}): {failures} failures, {errors} errors."
    identifiers: list[str] = []
    for match in _UNITTEST_FAILURE.finditer(tail):
        identifier = match.group(1)
        if (
            len(identifier) <= _MAX_IDENTIFIER_CHARS
            and identifier.rsplit(".", 1)[-1].startswith("test")
            and identifier not in identifiers
        ):
            identifiers.append(identifier)
            if len(identifiers) == _MAX_FAILURE_IDENTIFIERS:
                break
    if identifiers:
        result += " Tests: " + ", ".join(identifiers) + "."
    return result


# Only bounded numeric summaries and compiler error codes cross this boundary;
# raw test output can contain credentials, paths and untrusted instructions.
_RUST_COUNTS = re.compile(r"^test result: FAILED\. ([0-9]{1,6}) passed; ([0-9]{1,6}) failed;", re.MULTILINE)
_RUST_CODE = re.compile(r"^error\[(E[0-9]{4})\]:", re.MULTILINE)
_PYTEST_COUNTS = re.compile(r"^=+ ([0-9]{1,6}) failed(?:, [0-9]{1,6} passed)?(?:, [0-9]{1,6} skipped)? in [0-9.]+s =+$", re.MULTILINE)
_NPM_CODE = re.compile(r"^npm (?:ERR!|error) code (E[A-Z0-9]{1,24})$", re.MULTILINE)


def _portable_failure_summary(code: int, tail: str) -> str | None:
    if code == 124:
        return "Check failed (exit code 124): execution timeout."
    if code == 137:
        return "Check failed (exit code 137): process killed (resource limit or signal)."
    rust = _RUST_COUNTS.search(tail)
    if rust:
        return f"Check failed (exit code {code}): Rust tests: {rust[1]} passed, {rust[2]} failed."
    codes = list(dict.fromkeys(_RUST_CODE.findall(tail)))[:3]
    if codes:
        return f"Check failed (exit code {code}): Rust compiler codes: {', '.join(codes)}."
    pytest = _PYTEST_COUNTS.search(tail)
    if pytest:
        return f"Check failed (exit code {code}): pytest: {pytest[1]} failed."
    npm = _NPM_CODE.search(tail)
    if npm and npm[1] in {"ERESOLVE", "ENOENT", "EACCES", "ENOSPC", "ETIMEDOUT", "ECONNRESET", "EINTEGRITY", "ELIFECYCLE"}:
        return f"Check failed (exit code {code}): npm code {npm[1]}."
    return None


def _read_check_log(path: Path, *, tail: bool) -> str:
    """Open and inspect the same bounded regular file, without following a link."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return ""
            if tail:
                stream.seek(max(0, info.st_size - _CHECK_TAIL_BYTES))
                return stream.read(_CHECK_TAIL_BYTES).decode("utf-8", errors="replace")
            # Four UTF-8 bytes per character bound the prefix read; preserve
            # the previous text-mode newline normalization.
            text = stream.read(MAX_EXCERPT_CHARS * 4).decode("utf-8", errors="replace")
            return text.replace("\r\n", "\n").replace("\r", "\n")[:MAX_EXCERPT_CHARS]
    except OSError:
        return ""


def _resource_impossible(run: dict[str, Any]) -> bool:
    return str(run.get("error", "")).startswith("resource request is impossible:")


def _check_excerpt(run_id: str, run: dict[str, Any]) -> str:
    if run.get("status") == "failed" and _resource_impossible(run):
        # Admission refused the current candidate before a check ran. Older
        # logs do not explain this result; never project raw Broker diagnostics.
        return (
            "Verification did not start: the requested resources exceed Broker limits. "
            "Check the approved test profile and Broker limits before retrying."
        )
    attempts = run.get("attempts") or []
    if run.get("rebase_check"):
        # A previous generation's logs, or a check invalidated by a later
        # HEAD/ownership change, are not this candidate's verification proof.
        if run["status"] != "failed":
            return ""
        if run.get("error"):
            return _excerpt(run["error"])
        return _excerpt(attempts[-1].get("error")) if attempts else ""
    if not attempts:
        return ""
    attempt = attempts[-1]
    directory = attempt.get("directory")
    code = attempt.get("check_exit_code")
    failed = type(code) is int and code != 0
    fallback = (_portable_failure_summary(code, "") or f"Check failed (exit code {code}).") if failed else ""
    if code in (124, 137) or not isinstance(directory, str):
        return fallback
    for name in ("check.stderr.txt", "check.stdout.txt"):
        text = _read_check_log(Path(directory) / name, tail=failed)
        if failed:
            summary = _unittest_failure_summary(code, text) or _portable_failure_summary(code, text)
            if summary:
                return summary
        elif text:
            return text
    return fallback


def _run_step(run: dict[str, Any]) -> tuple[str, str]:
    """Classify the existing run's evidence, independent of permissions and lease."""
    if run.get("beads_outcome"):
        return "closed", "dev_results"

    status = run.get("status")
    if status == "awaiting_candidate":
        return status, "dev_submit_patch"
    if status in {"failed", "interrupted"}:
        if (
            len(run.get("attempts") or []) >= _MAX_ATTEMPTS
            or (run.get("error") and not run.get("attempts"))
            or _resource_impossible(run)
        ):
            return status, "dev_results"
        return status, "dev_resume"
    if status != "verified":
        return status if status in {"queued", "running", "cancelled"} else "unknown", "dev_results"

    attempts = run.get("attempts") or []
    tree = attempts[-1].get("verified_tree") if attempts else None
    if not tree:
        return "evidence_unavailable", "dev_results"
    review = run.get("review") or {}
    delivery = run.get("delivery") or {}
    local = run.get("local_publication") or {}
    decision = review.get("decision") if review.get("verified_tree") == tree else None
    if delivery or local:
        if decision != "approved" or (delivery and local):
            return "publication_conflict", "dev_results"
        if delivery:
            from mcp_lab.delivery import pull_request_url

            if ("tree" in delivery and delivery["tree"] != tree) or (
                "base_commit" in delivery and delivery["base_commit"] != run.get("base_commit")
            ):
                return "publication_conflict", "dev_results"
            # A local receipt is not a current GitHub status, let alone a merge.
            return ("pr_recorded" if pull_request_url(delivery) else "publication_pending"), "dev_results"
        if local.get("status") != "published" or local.get("tree_sha") != tree:
            return "publication_conflict", "dev_results"
        return "local_published", "dev_results"
    if review.get("decision") == "running":
        return "review_running", "dev_results"
    if decision == "changes_requested":
        return decision, "dev_submit_patch" if len(attempts) < _MAX_ATTEMPTS else "dev_results"
    if decision == "approved":
        return "needs_publication_approval", "dev_publish_preview"
    return "needs_review", "dev_review"


def _stale_base(run: dict[str, Any]) -> bool | None:
    from mcp_lab.state import StateBusy
    from mcp_lab.workspace_files import WorkspaceFileError, _workspace

    if not run.get("base_commit"):
        return None
    try:
        _, root, head, _ = _workspace(run["workspace_id"])
    except (WorkspaceFileError, StateBusy, OSError):
        return None
    return head != run["base_commit"] or run.get("workspace_path", str(root)) != str(root)


def _handoff(run: dict[str, Any], principal: str | None, *, can_write: bool = True) -> dict[str, Any]:
    """Run-ID continuation. Bead-ID context can additionally inspect the native lease."""
    _, tool = _run_step(run)
    if not can_write or tool == "dev_results":
        return {"tool": "dev_results"}
    if tool != "dev_publish_preview" and principal is not None and principal != run.get("beads_principal"):
        tool = "dev_claim"
    if not run.get("base_commit"):
        return {"tool": tool}
    stale = _stale_base(run)
    return {"tool": tool if stale is False else "dev_results", "stale_base": stale}


def _task_handoff(
    task: dict[str, Any], run: dict[str, Any], principal: str | None, *, can_write: bool,
) -> dict[str, Any]:
    stage, next_tool = _run_step(run)
    hint = {"task_id": task["id"], "run_id": run["id"], "base_commit": run.get("base_commit"),
            "stage": stage, "tool": "dev_results"}
    if task.get("status") == "closed":
        return {**hint, "stage": "closed"}
    if stage == "pr_recorded":
        return {**hint, "stale_base": _stale_base(run), "merged": None, "deployed": None,
                "external_check": "Check the recorded pull request, required CI and merge status in GitHub."}
    if next_tool == "dev_results":
        return hint
    stale = _stale_base(run)
    hint["stale_base"] = stale
    if not can_write or stale is not False or task.get("status") not in {"open", "in_progress"}:
        return hint
    if next_tool == "dev_publish_preview":
        # A preview does not grant ownership or authorize publication.
        return {**hint, "tool": next_tool}

    assignee = task.get("assignee")
    if task.get("status") == "open" and not assignee:
        return {**hint, "tool": "dev_claim", "after_claim": next_tool}
    if task.get("status") != "in_progress" or not assignee:
        return hint
    lease = task.get("lease_expires_at")
    try:
        expires = datetime.fromisoformat(lease) if isinstance(lease, str) else None
        if expires is None or expires.tzinfo is None:
            return hint
        expired = expires.timestamp() <= time.time()
    except (ValueError, OverflowError, OSError):
        return hint
    if expired:
        return {**hint, "tool": "dev_claim", "after_claim": next_tool}
    if principal == assignee == run.get("beads_principal") and run.get("beads_attempt"):
        return {**hint, "tool": next_tool}
    return {**hint, "lease_expires_at": lease}


def run_context(
    target: str, *, principal: str | None = None, workspace_id: str | None = None,
    text_field: str | None = None, text_offset: int = 0, text_limit: int = 2000, can_write: bool = True,
) -> dict[str, Any]:
    """Requirements and bounded context for a run or a Beads task.

    A pure read: it never refreshes the ownership lease.
    """
    _validate_principal(principal)
    if isinstance(target, str) and RUN_ID.fullmatch(target):
        if text_field is not None or text_offset != 0 or text_limit != 2000:
            raise ValueError("task text pagination requires a Beads task ID")
        run_id = _validate_run(target)
        run = get_run(run_id, read_only=not can_write)
        request = str(run.get("request") or "")
        return {
            "kind": "run",
            "run_id": run_id,
            "status": run.get("status"),
            "task_id": run.get("beads_task"),
            "workspace_id": run.get("workspace_id"),
            "project_id": run.get("project_id"),
            "workspace_path": run.get("workspace_path"),
            "base_commit": run.get("base_commit"),
            "spec_change": run.get("spec_change"),
            "request_excerpt": request[:MAX_CONTEXT_CHARS],
            "request_truncated": len(request) > MAX_CONTEXT_CHARS,
            "attempts": [_bounded_attempt(item) for item in (run.get("attempts") or [])[-5:]],
            "review": run.get("review"),
            "pull_request": (run.get("delivery") or {}).get("pull_request"),
            "local_publication": run.get("local_publication"),
            "beads_outcome": run.get("beads_outcome"),
            "ownership": _ownership_view(run, principal),
            "check_excerpt": _check_excerpt(run_id, run),
            "handoff": {
                **_handoff(run, principal, can_write=can_write),
                **({"checkpoint": {"revision": run["checkpoint"]["revision"],
                                    "has_draft": "sha256" in run["checkpoint"],
                                    "saved_at": run["checkpoint"]["saved_at"]}}
                   if run.get("checkpoint") else {}),
                "run_id": run_id,
                "task_id": run.get("beads_task"),
                "workspace_id": run.get("workspace_id"),
                "project_id": run.get("project_id"),
                "base_commit": run.get("base_commit"),
                "spec_change": run.get("spec_change"),
            },
        }
    if isinstance(target, str) and TASK_ID.fullmatch(target):
        if not isinstance(workspace_id, str) or not workspace_id:
            raise ValueError("a Beads task context needs the workspace_id of its workspace")
        view, record = beads_service._task_with_submission(
            _project_root(), workspace_id, target, manifest_path=_manifest_path(),
            text_field=text_field, text_offset=text_offset, text_limit=text_limit,
        )
        result = {"kind": "task", **view}
        if record is not None:
            result["handoff"] = _task_handoff(view["task"], record, principal, can_write=can_write)
        return result
    raise ValueError("target must be a workflow run ID or a Beads task ID")


def submit_result(
    run_id: str, *, patch_path: str | None = None, executor: str | None = None,
    principal: str | None = None, agent_id: str | None = None,
    attempt_id: str | None = None,
    patch_content: bytes | None = None,
) -> dict[str, Any]:
    """Submit an implementation result and run the verification check.

    The current attempt token is mandatory and is verified under the same
    lock as the mutation, so a superseded worker cannot merge its result.
    """
    _validate_run(run_id)
    _validate_principal(principal)
    if sum(item is not None for item in (patch_path, executor, patch_content)) != 1:
        raise ValueError("exactly one candidate input is required")
    run = get_run(run_id)
    token = _require_attempt(run, attempt_id, principal)
    result = resume_run(
        run_id, Path(patch_path) if patch_path else None, executor,
        require_beads_attempt=token,
        patch_content=patch_content,
    )
    attempts = result.get("attempts") or []
    # Refused submissions have no attempt yet. Earlier attempts are history,
    # not verification evidence for the newly submitted candidate.
    attempt = attempts[-1] if attempts and not result.get("pending_input") else None
    return {
        "run_id": run_id,
        "status": result.get("status"),
        "attempt": _bounded_attempt(attempt) if attempt else None,
        "verified_tree": attempt.get("verified_tree") if attempt and result["status"] == "verified" else None,
    }


def read_workspace_file(
    workspace_id: str, path: str, revision: str = "head",
) -> dict[str, Any]:
    """Read one bounded registered-workspace text file."""
    from mcp_lab.workspace_files import read_file

    return read_file(workspace_id, path, revision)


def workspace_git_status(workspace_id: str) -> dict[str, Any]:
    """Return bounded tracked/staged/unstaged/untracked Git state."""
    from mcp_lab.workspace_files import git_status

    return git_status(workspace_id)


def submit_patch(
    run_id: str, attempt_id: str, patch_content: str,
) -> dict[str, Any]:
    """Submit UTF-8 unified diff content without requiring a Core-local path."""
    _validate_run(run_id)
    run = get_run(run_id)
    token = _require_attempt(run, attempt_id, server_principal())
    payload = _patch_bytes(patch_content)
    _reject_credentials(token, patch_content)
    try:
        return submit_result(
            run_id, patch_content=payload, principal=server_principal(),
            attempt_id=token,
        )
    except RunBusyError as exc:
        raise RunBusyError(
            "A workflow operation is already running. Check dev_results; to submit a changed "
            "patch after it finishes, call dev_submit_patch directly without dev_resume."
        ) from exc


def rebase_work(
    run_id: str, attempt_id: str, expected_base: str, expected_head: str,
    expected_branch: str, expected_revision: int, expected_candidate_sha256: str,
) -> dict[str, Any]:
    """Queue an exact saved Beads candidate on a newer, explicitly scoped HEAD."""
    from mcp_lab.orchestrator import queue_rebase

    principal = server_principal()
    with _locked_run(_validate_run(run_id)) as (directory, run):
        _require_attempt(run, attempt_id, principal)
        return queue_rebase(
            directory, run, principal=principal, expected_base=expected_base,
            expected_head=expected_head, expected_branch=expected_branch,
            expected_revision=expected_revision, expected_candidate_sha256=expected_candidate_sha256,
        )


def _patch_bytes(patch_content: str) -> bytes:
    if not isinstance(patch_content, str):
        raise ValueError("patch must be UTF-8 unified diff text")
    try:
        payload = patch_content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("patch must be valid UTF-8") from exc
    if not payload or len(payload) > 2 * 1024 * 1024 or b"\0" in payload:
        raise ValueError("patch must contain 1 byte to 2 MiB of UTF-8 text without NUL")
    if not (payload.startswith(b"diff --git ") or payload.startswith(b"--- ")):
        raise ValueError("patch must use unified diff format")
    return payload


def _reject_credentials(attempt_id: str, *fields: str) -> None:
    if any(attempt_id in s or re.search(r"[0-9a-f]{32}\.[0-9a-f]{64}", s) for s in fields):
        raise ValueError("omit ownership credentials from checkpoints")


def _require_native_owner(run: dict[str, Any], principal: str) -> None:
    if beads_service.owner_of(
        _project_root(), run["workspace_id"], run["beads_task"], manifest_path=_manifest_path(),
    ) != principal:
        raise ValueError("task ownership transferred; retry dev_claim")


def _checkpoint_page(
    directory: Path, run: dict[str, Any], offset: int, expected: str | None,
) -> dict[str, Any]:
    from mcp_lab.delivery import _payload_page, _validate_export_page

    _validate_export_page(offset, expected)
    checkpoint = run["checkpoint"]
    result = {key: checkpoint[key] for key in ("revision", "progress", "next_step", "saved_at")}
    result.update(run_id=run["id"], base_commit=run["base_commit"], draft=None)
    if "sha256" in checkpoint:
        slot = checkpoint["slot"]
        if type(slot) is not int or slot not in (0, 1):
            raise ValueError("invalid checkpoint slot")
        raw = _read_patch(directory / f"handoff-{slot}.patch")
        result["draft"] = _payload_page(
            raw, offset, checkpoint["sha256"], format_name="diff-utf8-base64-v1",
            label="checkpoint", identity={"run_id": run["id"]},
        )
        if expected is not None and expected != checkpoint["sha256"]:
            raise ValueError("draft changed; restart from page_offset=0")
    elif offset or expected:
        raise ValueError("no draft to page")
    return result


def handoff(
    run_id: str, attempt_id: str, action: str, *, progress: str = "", next_step: str = "",
    patch: str | None = None, expected_revision: int = 0, confirmed: bool = False,
    page_offset: int = 0, expected_payload_sha256: str | None = None,
) -> dict[str, Any]:
    """Maintain one versioned checkpoint on the existing task submission."""
    _validate_run(run_id)
    principal = server_principal()
    with _locked_run(run_id) as (directory, run):
        _require_attempt(run, attempt_id, principal)
        _require_unfinished(run)
        checkpoint = run.get("checkpoint") or {}
        revision = checkpoint.get("revision", 0)
        if action == "read":
            if not checkpoint:
                raise ValueError("no checkpoint saved")
            _require_native_owner(run, principal)
            return _checkpoint_page(directory, run, page_offset, expected_payload_sha256)
        if type(expected_revision) is not int or revision != expected_revision:
            raise ValueError("checkpoint revision changed; refresh dev_context")
        if run["status"] not in ("awaiting_candidate", "failed", "interrupted", "verified"):
            raise ValueError("wait for the active verification")
        if action == "release":
            if confirmed is not True or not checkpoint:
                raise ValueError("release requires a saved checkpoint and explicit agent confirmation")
            _require_native_owner(run, principal)
            # Fence first. A failed native CAS must never resurrect the previous token.
            run.pop("beads_attempt", None)
            run.pop("beads_principal", None)
            run.pop("beads_label", None)
            _save(directory, run)
            beads_service.release(_project_root(), run["workspace_id"], run["beads_task"], principal,
                                  manifest_path=_manifest_path())
            return {"run_id": run_id, "revision": revision, "released": True}
        if action != "save":
            raise ValueError("choose save, read or release")
        if any(not isinstance(s, str) or not s.strip() or len(s) > 2000 or "\0" in s
               for s in (progress, next_step)):
            raise ValueError("progress and next_step each require 1 to 2000 characters")
        draft = _patch_bytes(patch) if patch is not None else None
        _reject_credentials(attempt_id, progress, next_step, patch or "")
        heartbeat_work(run_id, principal=principal, attempt_id=attempt_id)
        _stage_checkpoint(directory, run, progress, next_step, draft)
        _save(directory, run)
        return {"run_id": run_id, "revision": revision + 1, "has_draft": "sha256" in run["checkpoint"]}


def review_work(run_id: str, attempt_id: str) -> dict[str, Any]:
    """Run the operator-configured independent reviewer for the current attempt."""
    _validate_run(run_id)
    run = get_run(run_id)
    token = _require_attempt(run, attempt_id, server_principal())
    reviewer = os.environ.get("MCP_LAB_REVIEWER")
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise ValueError("MCP_LAB_REVIEWER must name the operator-approved reviewer executable")
    from mcp_lab.orchestrator import review_run

    review_memory = os.environ.get("MCP_LAB_REVIEW_MEMORY_BYTES")
    extra: dict[str, Any] = {}
    if review_memory:
        try:
            budget = int(review_memory)
        except ValueError as exc:
            raise ValueError("MCP_LAB_REVIEW_MEMORY_BYTES must be an integer of at least 1 MiB") from exc
        if budget < 1024 * 1024:
            raise ValueError("MCP_LAB_REVIEW_MEMORY_BYTES must be an integer of at least 1 MiB")
        extra["memory_bytes"] = budget
    reviewed = review_run(run_id, reviewer, require_beads_attempt=token, **extra)
    review = reviewed.get("review") or {}
    return {
        "run_id": run_id,
        "status": reviewed.get("status"),
        "decision": review.get("decision"),
        "verified_tree": review.get("verified_tree"),
        "summary": _excerpt(review.get("summary"), 2000),
        "error": _excerpt(review.get("error"), 1000),
    }


def publish_preview(
    run_id: str, *, page_offset: int | None = None,
    expected_payload_sha256: str | None = None, combine_with: list[str] | None = None,
) -> dict[str, Any]:
    """Preview one candidate or a new, unverified integration proposal."""
    from mcp_lab.delivery import _payload_page, _validate_export_page, preview_run

    if combine_with is not None:
        from mcp_lab.integration import prepare_integration

        offset = 0 if page_offset is None else page_offset
        _validate_export_page(offset, expected_payload_sha256)
        proposal = prepare_integration([run_id, *combine_with])
        raw = proposal.pop("patch").encode("utf-8")
        return _payload_page(
            raw, offset, expected_payload_sha256, format_name="integration-patch-base64-v1",
            label="integration", identity=proposal,
        )

    return preview_run(
        run_id, page_offset=page_offset,
        expected_payload_sha256=expected_payload_sha256,
    )


def publish_export(
    run_id: str, attempt_id: str, *, confirmed: bool,
    page_offset: int | None = None, expected_payload_sha256: str | None = None,
) -> dict[str, Any]:
    """Export a reviewed candidate for ChatGPT's connected GitHub integration after confirmation."""
    _validate_run(run_id)
    if not confirmed:
        raise ValueError("publication export requires explicit user confirmation")
    run = get_run(run_id)
    token = _require_attempt(run, attempt_id, server_principal())
    from mcp_lab import delivery

    return delivery.export_run(
        run_id, require_beads_attempt=token, page_offset=page_offset,
        expected_payload_sha256=expected_payload_sha256,
    )


def publish_local(
    run_id: str,
    attempt_id: str,
    *,
    confirmed: bool,
) -> dict[str, Any]:
    """Create the reviewed local Git branch after explicit user confirmation."""
    _validate_run(run_id)
    if confirmed is not True:
        raise ValueError("local Git publication requires explicit user confirmation")
    run = get_run(run_id)
    token = _require_attempt(run, attempt_id, server_principal())
    from mcp_lab import delivery

    return delivery.publish_local_run(
        run_id,
        require_beads_attempt=token,
        confirmed=confirmed,
    )


def record_publication(
    run_id: str,
    attempt_id: str,
    *,
    repository: str,
    base: str,
    base_commit: str,
    branch: str,
    commit_sha: str,
    tree_sha: str,
    pull_request_url: str,
    draft: bool,
    confirmed: bool,
) -> dict[str, Any]:
    """Record a Draft PR created by ChatGPT's connected GitHub integration."""
    _validate_run(run_id)
    if not confirmed:
        raise ValueError("publication receipt requires explicit user confirmation")
    run = get_run(run_id)
    token = _require_attempt(run, attempt_id, server_principal())
    from mcp_lab import delivery

    return delivery.record_external_publication(
        run_id,
        repository=repository,
        base=base,
        base_commit=base_commit,
        branch=branch,
        commit_sha=commit_sha,
        tree_sha=tree_sha,
        pull_request_url=pull_request_url,
        draft=draft,
        confirmed=confirmed,
        require_beads_attempt=token,
    )


def run_results(
    run_id: str, *, principal: str | None = None, can_write: bool = True,
) -> dict[str, Any]:
    """Execution and review results for one run.

    Never refresh the ownership lease or disclose the attempt token. Only
    the full profile can migrate legacy state during lookup.
    """
    _validate_run(run_id)
    _validate_principal(principal)
    run = get_run(run_id, read_only=not can_write)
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
        "local_publication": run.get("local_publication"),
        "beads_outcome": run.get("beads_outcome"),
        "ownership": _ownership_view(run, principal),
        "check_excerpt": _check_excerpt(run_id, run),
    }


_QUEUE_CURSOR_LIMIT = 512


class _DuplicateCursorField(ValueError):
    """A syntactically valid but ambiguous queue cursor."""


def _workspace_queue(workspace_id: str, cursor: str | None, limit: int, view: str) -> dict[str, Any]:
    from mcp_lab.workspace_files import _workspace

    # Scope is a freshness boundary: a previous HEAD cannot authorize paging.
    workspace, _, head_sha, _ = _workspace(workspace_id)
    workspace_id = workspace.id
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")
    scope = {"workspace_id": workspace_id, "head_sha": head_sha}
    if view == "unfinished":
        scope["view"] = view
    offset = 0
    expected_sequence = None
    if cursor is not None:
        if not isinstance(cursor, str) or len(cursor) > _QUEUE_CURSOR_LIMIT or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor):
            raise ValueError("invalid queue cursor")
        try:
            raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
            # Reject ambiguous objects instead of letting the last field win.
            def unique_fields(pairs):
                fields = dict(pairs)
                if len(fields) != len(pairs):
                    raise _DuplicateCursorField
                return fields

            token = json.loads(raw, object_pairs_hook=unique_fields)
        except _DuplicateCursorField as exc:
            raise ValueError("queue cursor does not match this workspace and HEAD") from exc
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError("invalid queue cursor") from exc
        if (not isinstance(token, dict) or set(token) != {*scope, "sequence", "offset"}
                or any(token[key] != value for key, value in scope.items())
                or type(token["sequence"]) is not int or token["sequence"] < 0
                or type(token["offset"]) is not int or not 0 <= token["offset"] <= 2**63 - 1):
            raise ValueError("queue cursor does not match this workspace and HEAD")
        expected_sequence, offset = token["sequence"], token["offset"]

    reader = run_store.unfinished_page if view == "unfinished" else run_store.candidate_page
    sequence, rows = reader(workspace_id, expected_sequence, offset, limit)
    page = []
    for row in rows[:limit]:
        if view == "unfinished":
            page.append({
                "run_id": row["id"], "task_id": row["task"], "status": row["status"],
                "base_sha": row["base"], "stale_base": row["base"] != head_sha,
                "revision": row["revision"] or 0, "saved_at": row["saved_at"],
                "has_draft": bool(row["has_draft"]), "tool": "dev_context",
            })
            continue
        conflict = bool(row["mismatch"] or (row["approved"] and row["opposed"]))
        page.append({
            "run_id": row["id"], "base_sha": row["base"], "tree_sha": row["tree"],
            "review_decision": None if conflict else row["decision"],
            "conflict": conflict,
            "published": bool(row["publications"]),
            "publication_count": row["publications"],
            "stale_base": row["base"] != head_sha,
            "merged": None, "deployed": None,
            "duplicate_count": row["copies"] - 1,
        })
    next_offset = offset + len(page)
    next_cursor = None
    if len(rows) > limit:
        encoded = json.dumps({**scope,
                              "sequence": sequence, "offset": next_offset}, separators=(",", ":")).encode()
        next_cursor = base64.urlsafe_b64encode(encoded).decode().rstrip("=")
    key = "runs" if view == "unfinished" else "candidates"
    return {**scope, key: page, "next_cursor": next_cursor}


def _profile_capacity(workspace_id: str) -> dict[str, Any]:
    """Estimate how many more Workers fit if all use the same profile."""
    from mcp_lab.broker import query_broker_capacity
    from mcp_lab.orchestrator import _broker_dispatch_budget
    from mcp_lab.resources import RUN_CPUS, RUN_DISK_BYTES, ResourceReport, cpu_budget
    from mcp_lab.state import resolve_workspace

    workspace, _ = resolve_workspace(workspace_id)
    default_id, profiles = _load_test_profiles()
    default_id = _workspace_profile_default(workspace.id, default_id, profiles)
    sampled_at = datetime.now(UTC).isoformat()
    try:
        host = report(default_state_dir())
    except (OSError, ValueError):
        host = ResourceReport(None, None, None)
    try:
        health = query_broker_capacity(timeout=1.0)
    except (OSError, ValueError):
        health = None
    if not isinstance(health, dict) or health.get("status") != "ok" or health.get("stale"):
        health = {}
    remaining = _broker_dispatch_budget(health)
    current = health.get("current")
    reserved = current.get("cpus") if isinstance(current, dict) else None
    unknown = []
    if None in (host.cpu_slots, host.memory_bytes, host.disk_bytes):
        unknown.append("host")
    if (remaining is None or "workers" not in health["available"]
            or type(reserved) not in (int, float) or not 0 <= reserved < float("inf")):
        unknown.append("broker")
        reserved = 0

    # Host CPU is a quota. Broker availability and host free memory/disk
    # are already net. Keep fractional CPUs until the final division.
    cpu = None
    if host.cpu_slots is not None:
        cpu = max(0, cpu_budget(host.cpu_slots) - cpu_budget(reserved))
    memory = host.memory_bytes
    caps = [] if host.disk_bytes is None else [host.disk_bytes // RUN_DISK_BYTES]
    if remaining is not None:
        slots, free_cpu, free_memory = remaining
        caps.append(slots)  # includes the shared PID budget and optional Worker cap
        cpu = free_cpu if cpu is None else min(cpu, free_cpu)
        memory = free_memory if memory is None else min(memory, free_memory)

    def ceiling(profile: dict[str, Any]) -> int | None:
        bounds = caps.copy()
        if cpu is not None:
            bounds.append(cpu // cpu_budget(profile.get("cpus", RUN_CPUS)))
        if memory is not None:
            bounds.append(memory // profile.get("memory_bytes", RUN_MEMORY_BYTES))
        value = min(bounds, default=None)
        # A known zero is conclusive even if another probe failed.
        return None if unknown and value != 0 else value

    return {
        "workspace_id": workspace.id, "view": "capacity", "default_profile_id": default_id,
        "advisory": True, "sampled_at": sampled_at, "unknown_sources": unknown,
        "standard_worker_slots": ceiling({}),
        "profile_slots": {name: ceiling(profiles[name]) for name in sorted(profiles)},
    }


def queue_view(
    workspace_id: str | None = None, cursor: str | None = None, limit: int = 20,
    *, view: str = "candidates",
) -> dict[str, Any]:
    """Queue depth, active workers, capacity and recent runs, or a scoped inventory."""
    if view == "capacity":
        if workspace_id is None or cursor is not None or limit != 20:
            raise ValueError("capacity requires workspace_id and does not support paging")
        return _profile_capacity(workspace_id)
    if view not in ("candidates", "unfinished") or (view == "unfinished" and workspace_id is None):
        raise ValueError("choose a workspace_id and a valid queue view")
    if workspace_id is not None:
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise ValueError("workspace_id must identify a registered workspace")
        return _workspace_queue(workspace_id, cursor, limit, view)
    if cursor is not None or limit != 20:
        raise ValueError("cursor and limit require workspace_id")
    counts, failure_counts, recent = run_store.queue_snapshot(RECENT_RUN_LIMIT)
    try:
        host_capacity = budget_slots(report(default_state_dir()), RUN_MEMORY_BYTES)
    except (OSError, ValueError):
        host_capacity = 1
    # Broker capacity is advisory: query it lazily so this read-only view does
    # not pay the cost when the broker is not configured or unreachable.
    broker_capacity: dict[str, Any] | None = None
    capacity = host_capacity
    try:
        from mcp_lab.broker import advisory_capacity

        broker_capacity, capacity = advisory_capacity(host_capacity)
    except (OSError, ValueError, ImportError):
        pass
    return {
        "counts": counts,
        "failure_counts": failure_counts,
        "queued": counts.get("queued", 0),
        "running": counts.get("running", 0),
        "worker_capacity": capacity,
        "host_resource_slots": host_capacity,
        "broker_capacity": broker_capacity,
        "effective_worker_capacity": capacity,
        "recent_runs": recent,
    }


def heartbeat_work(
    run_id: str, *, principal: str | None = None, attempt_id: str | None = None,
) -> dict[str, Any]:
    """Explicitly renew the native ownership lease for long agent work.

    The authorized owner only: a missing or superseded token is refused
    rather than bypassed, and a transferred ownership is reported instead
    of silently renewed.
    """
    _validate_run(run_id)
    _validate_principal(principal)
    run = get_run(run_id)
    token = _require_attempt(run, attempt_id, principal)
    _require_unfinished(run)
    task_id = run.get("beads_task")
    if not isinstance(task_id, str):
        raise ValueError("the run has no Beads task to renew")
    refreshed = beads_service.heartbeat(
        _project_root(), str(run.get("workspace_id")), task_id,
        principal if principal is not None else str(run.get("beads_principal")),
        manifest_path=_manifest_path(),
    )
    if not refreshed:
        raise ValueError("the task ownership was transferred; re-claim it")
    return {"run_id": run_id, "ownership_current": True, "attempt_id": token}


def resume_work(
    run_id: str, *, principal: str | None = None, attempt_id: str | None = None,
) -> dict[str, Any]:
    """Resume interrupted work: retry a failed run or recover an in-flight one.

    The current attempt token is mandatory and verified under the same lock
    as the mutation.
    """
    _validate_run(run_id)
    _validate_principal(principal)
    run = get_run(run_id)
    token = _require_attempt(run, attempt_id, principal)
    status = run.get("status")
    if status == "failed":
        result = retry_run(run_id, require_beads_attempt=token)
    elif status == "awaiting_candidate":
        raise ValueError("no submitted candidate to resume; prepare the diff and call dev_submit_patch")
    elif status in {"queued", "interrupted", "running"}:
        result = resume_run(
            run_id, None, None, recover=True, require_beads_attempt=token,
        )
    else:
        raise ValueError("this run has nothing to resume")
    return {"run_id": run_id, "status": result.get("status")}


def complete_work(
    run_id: str, *, principal: str | None = None, attempt_id: str | None = None,
) -> dict[str, Any]:
    """Close the originating Beads task with the verified run receipt.

    The current attempt token is mandatory; the native close is a CAS
    update guarded by the ownership principal, so a handoff between the
    check and the write can never be overwritten and exactly one owner
    ever records the outcome.
    """
    _validate_run(run_id)
    _validate_principal(principal)
    run = get_run(run_id)
    token = _require_attempt(run, attempt_id, principal)
    result = beads_service.complete_run(run_id, require_beads_attempt=token)
    return {
        "run_id": run_id,
        "status": result.get("status"),
        "beads_outcome": result.get("beads_outcome"),
    }
