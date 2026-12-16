"""Read-only orientation after explicit workspace selection. No cached authority."""
from __future__ import annotations

import json
from typing import Any

from mcp_lab import beads, codebase, developer, openspec, projects, workspace_files, workspace_metadata
from mcp_lab.state import guarded_operation
from mcp_lab.status import current_project_root


def _work(workspace_id: str, metadata: dict[str, Any]) -> dict[str, Any]:
    if metadata["status"] != "ready":
        return {"status": metadata["status"]}
    try:
        tasks = developer.list_ready_tasks(workspace_id)
    except beads.BeadsReadError as exc:
        return {"status": "unavailable", "reason": exc.code}
    except PermissionError:
        return {"status": "unavailable", "reason": "metadata_inaccessible"}
    return {
        "status": "ready", "ready_count": len(tasks), "ready": tasks[:10],
        "more": len(tasks) > 10, "list_tool": "dev_tasks",
    }


def _changes(workspace_id: str, metadata: dict[str, Any]) -> dict[str, Any]:
    if not metadata["readable"]:
        return {"status": metadata["status"]}
    try:
        result = openspec.list_items(current_project_root(), workspace_id)
        changes = json.loads(result.stdout)["changes"]
        if result.returncode or not isinstance(changes, list) or not all(isinstance(c, dict) for c in changes):
            raise ValueError("invalid OpenSpec changes")
    except openspec.OpenSpecError as exc:
        return {"status": "unavailable", "reason": exc.code}
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return {"status": "unavailable", "reason": "invalid_output"}
    return {
        "status": metadata["status"], "count": len(changes),
        "changes": [{k: c[k] for k in ("name", "status", "completedTasks", "totalTasks") if k in c}
                    for c in changes[:10]],
        "more": len(changes) > 10, "list_tool": "openspec_list",
    }


@guarded_operation
def workspace_context(
    workspace_id: str, *, access_profile: str, coverage_paths: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Use existing authorities. Every subsequent action still checks its own preconditions."""
    metadata = workspace_metadata.status(workspace_id)
    workspace_id = metadata["workspace_id"]
    full = access_profile == "full"
    matches = [{"id": p.id, "mode": p.mode, "repository": p.repository}
               for p in projects.projects_for_workspace(workspace_id)]
    try:
        profiles = developer.list_test_profiles(workspace_id)
    except ValueError:
        profiles = {"status": "unavailable"}
    result: dict[str, Any] = {
        "workspace_id": workspace_id, "access_profile": access_profile, "projects": matches,
        "metadata": metadata, "test_profiles": profiles,
        "beads": _work(workspace_id, metadata["beads"]),
        "openspec": _changes(workspace_id, metadata["openspec"]),
        "entry_points": [], "codebase": {"status": "unavailable"},
    }
    tools = ["workspace_metadata_status"]
    if result["beads"]["status"] == "ready":
        tools.extend(("dev_tasks", "dev_task_search", "dev_context"))
    elif full and metadata["beads"]["status"] == "missing":
        tools.append("dev_task_create")
    if metadata["openspec"]["readable"]:
        tools.extend(("openspec_list", "openspec_show"))
    try:
        git = workspace_files.git_status(workspace_id, include_diff_stats=False)
    except workspace_files.WorkspaceFileError:
        result["git"] = {"status": "unavailable"}
        result["next_tools"] = ["dev_git_status", *tools]
        return result
    result["git"] = {key: git[key] for key in ("head_sha", "branch", "clean", "truncated")}
    if full:
        result["entry_points"] = workspace_files.entry_points(workspace_id, git["head_sha"])
        tools.insert(0, "dev_read_file")
    result["unfinished"] = developer.queue_view(workspace_id, limit=5, view="unfinished")
    tools.extend(("dev_queue", "codebase_status"))
    try:
        index = codebase.index_status(current_project_root(), workspace_id, coverage_paths=coverage_paths)
    except (codebase.CodebaseMemoryError, OSError):
        pass
    else:
        receipt = index.get("receipt") or {}
        status, reasons = index["status"], index["reasons"]
        if index["fresh"] and (not git["clean"] or git["head_sha"] != receipt.get("git_head_sha")):
            status, reasons = "stale", ["workspace_changed"]
        verified = bool(coverage_paths and index["fresh"] and status == "fresh")
        result["codebase"] = {
            "status": status, "reasons": reasons, "indexed_head": receipt.get("git_head_sha"),
            "verified_coverage": list(coverage_paths) if verified else [],
            "coverage_check_required": not verified,
        }
        if verified:
            tools.extend(("codebase_search", "codebase_trace"))
        elif full and git["clean"] and status in ("missing", "stale") and "workspace_changed" not in reasons:
            tools.append("codebase_index")
    result["next_tools"] = tools
    return result
