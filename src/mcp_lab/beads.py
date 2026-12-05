"""Read task details from the pinned Beads CLI in one registered workspace."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from mcp_lab._process import run_bounded_process
from mcp_lab.state import private_state_dir, resolve_workspace

TASK_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}")
_TASK_FIELDS = ("id", "title", "status", "priority", "issue_type", "assignee", "dependency_count")


def _read_task(
    project_root: Path, workspace_id: str, task_id: str, *,
    manifest_path: Path | None, ready: bool = False,
) -> dict[str, Any]:
    from mcp_lab.artifacts import component_install_status

    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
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
                raise ValueError(f"Beads could not read task {task_id} (exit {result.returncode})")
            return json.loads(result.stdout)

        if ready:
            # Beads 1.3.4 rejects combining its ready query with an ID filter.
            eligible = read("ready", "--brief", "--limit", "0", "--json")
            if not isinstance(eligible, list):
                raise ValueError("Beads did not return a ready task list")
            if not any(isinstance(item, dict) and item.get("id") == task_id for item in eligible):
                raise ValueError(f"Beads task {task_id} is missing or not ready")
        records = read("show", task_id, "--json", "--brief-deps")
    if (
        not isinstance(records, list) or len(records) != 1
        or not isinstance(records[0], dict) or records[0].get("id") != task_id
    ):
        raise ValueError("Beads did not return the exact requested task ID")
    return records[0]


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
    task = _read_task(project_root, workspace_id, task_id, manifest_path=manifest_path, ready=True)
    title = task.get("title")
    description = task.get("description") or ""
    if not isinstance(title, str) or not title.strip() or not isinstance(description, str):
        raise ValueError("Beads did not return a valid task title and description")
    return "\n\n".join(part for part in (title.strip(), description.strip()) if part)


def inspect_task(
    project_root: Path, workspace_id: str, task_id: str, *, manifest_path: Path | None = None,
) -> dict[str, Any]:
    from mcp_lab.run_store import find_submission

    entry = _read_task(project_root, workspace_id, task_id, manifest_path=manifest_path)
    task = {field: entry[field] for field in _TASK_FIELDS if field in entry}
    record = find_submission(workspace_id, f"beads:{task_id}")
    run = None
    if record is not None and record.get("beads_task") == task_id:
        run = {
            "id": record["id"], "status": record["status"], "attempts": len(record["attempts"]),
            "spec_change": record.get("spec_change"),
            "pull_request": (record.get("delivery") or {}).get("pull_request"),
        }
    return {"task": task, "run": run}
