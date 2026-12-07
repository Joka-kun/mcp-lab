"""Read task details from the pinned Beads CLI in one registered workspace."""
from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mcp_lab._process import run_bounded_process
from mcp_lab.state import private_state_dir, resolve_workspace

TASK_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}")
_TASK_FIELDS = ("id", "title", "status", "priority", "issue_type", "assignee", "dependency_count")


@contextmanager
def _reader(
    project_root: Path, workspace_id: str, manifest_path: Path | None,
) -> Iterator[Callable[..., Any]]:
    from mcp_lab.artifacts import component_install_status

    _, root = resolve_workspace(workspace_id)
    store = root / ".beads"
    if store.is_symlink() or not store.is_dir():
        raise ValueError("the workspace needs an existing local .beads directory")
    executable = component_install_status(project_root, "beads", manifest_path=manifest_path)
    if executable is None:
        raise ValueError("pinned Beads is not installed; run components install beads")
    with tempfile.TemporaryDirectory(prefix="beads-view-", dir=private_state_dir()) as temporary:
        environment = {
            "PATH": os.defpath, "HOME": temporary, "TMPDIR": temporary,
            "BEADS_DIR": str(store), "BD_DISABLE_METRICS": "1", "CI": "true",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        }
        def read(*arguments: str) -> Any:
            result = run_bounded_process(
                [str(executable), "--readonly", "--sandbox", *arguments],
                cwd=root, environment=environment, timeout_seconds=30,
                max_total_output_bytes=1024 * 1024,
            )
            if result.returncode:
                raise ValueError(f"Beads {arguments[0]} could not read tasks (exit {result.returncode})")
            return json.loads(result.stdout)

        yield read



def complete_run(
    run_id: str, *, require_beads_attempt: str | None = None,
) -> dict[str, Any]:
    """Close the originating task with a retry-safe reviewed run receipt.

    The close is a native CAS update guarded by the run's ownership
    principal (Beads exits 13 when the precondition no longer holds and
    writes nothing), so a handoff between the check and the write can
    never be overwritten. The receipt is stored in the task notes and in
    the Beads audit trail under the owner's actor identity.
    """
    from mcp_lab.artifacts import component_install_status
    from mcp_lab.orchestrator import _locked_run, _save

    with _locked_run(run_id) as (directory, run):
        if require_beads_attempt is not None:
            current = run.get("beads_attempt")
            if not isinstance(current, str) or current != require_beads_attempt:
                raise ValueError("the attempt is no longer current; re-claim the task")
        admission = run.get("beads_admission")
        task_id = run.get("beads_task")
        review = run.get("review") or {}
        if not admission or not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise ValueError("the run was not admitted from a Beads task")
        if run["status"] != "verified" or review.get("decision") != "approved":
            raise ValueError("the Beads outcome requires verification and an approved review")
        tree = review.get("verified_tree")
        if not isinstance(tree, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree):
            raise ValueError("the approved review does not identify a valid tree")
        attempts = run.get("attempts") or []
        if not attempts or attempts[-1].get("verified_tree") != tree:
            raise ValueError("the review does not match the latest verified tree")
        reason = f"MCP Lab run {run_id} tree {tree}"
        receipt = {"task_id": task_id, "reason": reason}
        previous = run.get("beads_outcome")
        if previous is not None and previous != receipt:
            raise ValueError("the run already has a different Beads outcome")

        project_root = Path(admission["root"])
        manifest = Path(admission["manifest"]) if admission["manifest"] else None
        _, workspace = resolve_workspace(run["workspace_id"])
        if str(workspace) != run["workspace_path"]:
            raise ValueError("registered workspace path changed after the run started")
        store = workspace / ".beads"
        if store.is_symlink() or not store.is_dir():
            raise ValueError("the workspace needs an existing local .beads directory")
        executable = component_install_status(project_root, "beads", manifest_path=manifest)
        if executable is None:
            raise ValueError("pinned Beads is not installed; run components install beads")
        principal = run.get("beads_principal")
        guarded = isinstance(principal, str)

        with tempfile.TemporaryDirectory(prefix="beads-update-", dir=private_state_dir()) as temporary:
            environment = {
                "PATH": os.defpath, "HOME": temporary, "TMPDIR": temporary,
                "BEADS_DIR": str(store), "BD_DISABLE_METRICS": "1", "CI": "true",
                "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            }

            def command(*arguments: str) -> Any:
                result = run_bounded_process(
                    [str(executable), "--sandbox", *arguments],
                    cwd=workspace, environment=environment, timeout_seconds=30,
                    max_total_output_bytes=1024 * 1024,
                )
                if result.returncode:
                    raise ValueError(f"Beads {arguments[0]} failed (exit {result.returncode})")
                return json.loads(result.stdout) if "--json" in arguments else None

            task = _exact_task(command, task_id)
            if task.get("status") == "closed":
                if task.get("close_reason") != reason and task.get("notes") != reason:
                    raise ValueError("Beads task was closed with a different outcome")
            else:
                if previous is not None:
                    raise ValueError("the Beads task was reopened after the recorded outcome")
                if guarded:
                    result = run_bounded_process(
                        [
                            str(executable), "--sandbox", "--actor", principal,
                            "update", task_id,
                            "--if-assignee", principal, "--if-status", "in_progress",
                            "--status", "closed", "--notes", reason, "--json",
                        ],
                        cwd=workspace, environment=environment, timeout_seconds=30,
                        max_total_output_bytes=1024 * 1024,
                    )
                    if result.returncode == 13:
                        raise OwnershipError(
                            "the task ownership was transferred before completion"
                        )
                    if result.returncode:
                        raise ValueError(f"Beads update failed (exit {result.returncode})")
                else:
                    command("close", task_id, "--reason", reason)
                task = _exact_task(command, task_id)
                if task.get("status") != "closed" or (
                    task.get("close_reason") != reason and task.get("notes") != reason
                ):
                    raise RuntimeError("Beads did not confirm the requested outcome")
        if previous is None:
            run["beads_outcome"] = receipt
            _save(directory, run)
        return run

def _ready(read: Callable[..., Any]) -> list[dict[str, Any]]:
    # Beads 1.3.4 rejects combining its ready query with an ID filter.
    rows = read("ready", "--brief", "--limit", "0", "--json")
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("id"), str) and TASK_ID.fullmatch(row["id"])
        for row in rows
    ):
        raise ValueError("Beads did not return a valid ready task list")
    return rows


def _exact_task(read: Callable[..., Any], task_id: str) -> dict[str, Any]:
    records = read("show", task_id, "--json", "--brief-deps")
    if (
        not isinstance(records, list) or len(records) != 1
        or not isinstance(records[0], dict) or records[0].get("id") != task_id
    ):
        raise ValueError("Beads did not return the exact requested task ID")
    return records[0]


def _request(task: dict[str, Any]) -> str:
    title = task.get("title")
    description = task.get("description") or ""
    if not isinstance(title, str) or not title.strip() or not isinstance(description, str):
        raise ValueError("Beads did not return a valid task title and description")
    return "\n\n".join(part for part in (title.strip(), description.strip()) if part)


def next_request(
    project_root: Path, workspace_id: str, *, manifest_path: Path | None = None,
) -> tuple[str, str] | None:
    from mcp_lab.run_store import submitted_keys

    with _reader(project_root, workspace_id, manifest_path) as read:
        tasks = _ready(read)
        known = submitted_keys(workspace_id, [f"beads:{task['id']}" for task in tasks])
        candidates = [task for task in tasks if f"beads:{task['id']}" not in known]
        if not candidates:
            return None
        if not all(type(task.get("priority")) is int for task in candidates):
            raise ValueError("Beads did not return numeric task priorities")
        task_id = min(candidates, key=lambda task: (task["priority"], task["id"]))["id"]
        return task_id, _request(_exact_task(read, task_id))


def is_ready(
    project_root: Path, workspace_id: str, task_id: str, *, manifest_path: Path | None = None,
) -> bool:
    with _reader(project_root, workspace_id, manifest_path) as read:
        return any(item["id"] == task_id for item in _ready(read))


def list_ready(
    project_root: Path, workspace_id: str, *, manifest_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Bounded ready-task listing for agent discovery over MCP."""
    with _reader(project_root, workspace_id, manifest_path) as read:
        rows = _ready(read)
    return [
        {field: row[field] for field in ("id", "title", "status", "priority", "assignee") if field in row}
        for row in rows
    ]


def ready_request(
    project_root: Path, workspace_id: str, task_id: str, *, manifest_path: Path | None = None,
) -> str:
    from mcp_lab.run_store import find_submission

    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    previous = find_submission(workspace_id, f"beads:{task_id}")
    if previous is not None and previous.get("beads_task") == task_id:
        # A reply may have been lost and the task may have since left the ready list.
        # start_run still verifies the rest of the original submission.
        return previous["request"]
    with _reader(project_root, workspace_id, manifest_path) as read:
        if not any(item["id"] == task_id for item in _ready(read)):
            raise ValueError(f"Beads task {task_id} is missing or not ready")
        return _request(_exact_task(read, task_id))


def inspect_task(
    project_root: Path, workspace_id: str, task_id: str, *, manifest_path: Path | None = None,
) -> dict[str, Any]:
    from mcp_lab.run_store import find_submission

    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    with _reader(project_root, workspace_id, manifest_path) as read:
        entry = _exact_task(read, task_id)
    task = {field: entry[field] for field in _TASK_FIELDS if field in entry}
    record = find_submission(workspace_id, f"beads:{task_id}")
    run = None
    if record is not None and record.get("beads_task") == task_id:
        run = {
            "id": record["id"], "status": record["status"], "attempts": len(record["attempts"]),
            "spec_change": record.get("spec_change"),
            "pull_request": (record.get("delivery") or {}).get("pull_request"),
        }
        if record.get("dispatch_wait"):
            run["dispatch_wait"] = record["dispatch_wait"]
    return {"task": task, "run": run}


@contextmanager
def _writer(
    project_root: Path, workspace_id: str, manifest_path: Path | None,
) -> Iterator[Callable[..., Any]]:
    """A bounded sandboxed Beads command runner for native ownership writes."""
    from mcp_lab.artifacts import component_install_status

    _, root = resolve_workspace(workspace_id)
    store = root / ".beads"
    if store.is_symlink() or not store.is_dir():
        raise ValueError("the workspace needs an existing local .beads directory")
    executable = component_install_status(project_root, "beads", manifest_path=manifest_path)
    if executable is None:
        raise ValueError("pinned Beads is not installed; run components install beads")
    with tempfile.TemporaryDirectory(prefix="beads-write-", dir=private_state_dir()) as temporary:
        environment = {
            "PATH": os.defpath, "HOME": temporary, "TMPDIR": temporary,
            "BEADS_DIR": str(store), "BD_DISABLE_METRICS": "1", "CI": "true",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        }

        def run(*arguments: str) -> tuple[int, str, str]:
            result = run_bounded_process(
                [str(executable), "--sandbox", *arguments],
                cwd=root, environment=environment, timeout_seconds=30,
                max_total_output_bytes=1024 * 1024,
            )
            return result.returncode, result.stdout, getattr(result, "stderr", "")

        yield run


class OwnershipError(ValueError):
    """A native Beads ownership operation could not complete."""


def _owned_issue(run: Callable[..., Any], task_id: str) -> dict[str, Any]:
    code, out, _ = run("show", task_id, "--json", "--brief-deps")
    if code:
        raise OwnershipError(f"Beads task {task_id} could not be read (exit {code})")
    try:
        records = json.loads(out)
    except ValueError as exc:
        raise OwnershipError("Beads did not return valid task JSON") from exc
    if (
        not isinstance(records, list) or len(records) != 1
        or not isinstance(records[0], dict) or records[0].get("id") != task_id
    ):
        raise OwnershipError("Beads did not return the exact requested task ID")
    return records[0]


def claim(
    project_root: Path, workspace_id: str, task_id: str, principal: str, *,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Own a Beads task for one principal with the native claim primitive.

    The claim is atomic: concurrent claimants converge on one owner. A claim
    that fails because the ownership lease expired is reclaimed first, so an
    abandoned task transfers on the next attempt. Returns the ownership
    status and the current owner principal.
    """
    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    if not isinstance(principal, str) or not principal:
        raise ValueError("a claim principal is required")
    with _writer(project_root, workspace_id, manifest_path) as run:
        code, _, _ = run("--actor", principal, "update", task_id, "--claim", "--json")
        if code == 0:
            return {"status": "claimed", "owner": principal}
        code, out, _ = run("reclaim", "--id", task_id, "--older-than", "0s", "--json")
        if code == 0:
            try:
                expired = json.loads(out).get("count") == 1
            except ValueError:
                expired = False
            if expired:
                code, _, _ = run("--actor", principal, "update", task_id, "--claim", "--json")
                if code == 0:
                    return {"status": "reclaimed", "owner": principal}
        issue = _owned_issue(run, task_id)
        if issue.get("status") == "in_progress" and issue.get("assignee"):
            return {"status": "claimed_by_agent", "owner": str(issue["assignee"])}
        raise OwnershipError(f"Beads task {task_id} is missing or not ready")


def heartbeat(
    project_root: Path, workspace_id: str, task_id: str, principal: str, *,
    manifest_path: Path | None = None,
) -> bool:
    """Refresh the owner's native lease; False when ownership transferred."""
    with _writer(project_root, workspace_id, manifest_path) as run:
        code, _, _ = run("--actor", principal, "heartbeat", task_id, "--json")
        return code == 0


def owner_of(
    project_root: Path, workspace_id: str, task_id: str, *,
    manifest_path: Path | None = None,
) -> str | None:
    """The principal holding the task's native ownership, or None."""
    with _writer(project_root, workspace_id, manifest_path) as run:
        issue = _owned_issue(run, task_id)
    if issue.get("status") == "in_progress" and issue.get("assignee"):
        return str(issue["assignee"])
    return None


def owned_request(
    project_root: Path, workspace_id: str, task_id: str, *,
    manifest_path: Path | None = None,
) -> str:
    """The run request for a task whose ownership was just claimed.

    Replays the recorded submission when one exists; otherwise reads the task
    itself. The native claim already enforced readiness and ownership, so the
    ready list is not re-checked: a task reclaimed after a crash is still
    describable while its ownership transfers.
    """
    from mcp_lab.run_store import find_submission

    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    previous = find_submission(workspace_id, f"beads:{task_id}")
    if previous is not None and previous.get("beads_task") == task_id:
        return previous["request"]
    with _reader(project_root, workspace_id, manifest_path) as read:
        return _request(_exact_task(read, task_id))
