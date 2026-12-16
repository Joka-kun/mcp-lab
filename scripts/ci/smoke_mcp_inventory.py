from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def unwrap(result: Any) -> Any:
    data = result.structured_content or {}
    return data.get("result", data) if isinstance(data, dict) else data


async def main() -> None:
    container_mode = os.environ.get("MCP_LAB_CONTAINER_MODE") == "1"
    root = Path(os.environ.get("MCP_LAB_ROOT", ".")).expanduser().resolve()
    env = os.environ.copy()
    command = os.environ.get("MCP_LAB_STDIO_COMMAND", "mcp-lab")
    configured_args = os.environ.get("MCP_LAB_STDIO_ARGS")
    args = json.loads(configured_args) if configured_args else [
        "--root", str(root), "server", "run",
    ]
    if not isinstance(args, list) or any(not isinstance(item, str) for item in args):
        raise RuntimeError("MCP_LAB_STDIO_ARGS must be a JSON string array")
    params = StdioServerParameters(
        command=command,
        args=args,
        env=env,
    )

    async with stdio_client(params, errlog=subprocess.DEVNULL) as (read, write):
        async with ClientSession(read, write) as session:
            initialized = await session.initialize()
            if "dev_workspace_context" not in (initialized.instructions or ""):
                raise RuntimeError("MCP startup is missing workspace orientation")
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            expected_tools = {
                "lab_status", "lab_backup", "developer_components", "workspace_list", "project_list",
                "project_discover", "workspace_unregister_preview", "host_diagnostics",
                "docker_inventory", "codebase_search", "codebase_trace", "codebase_status",
                "openspec_list", "openspec_show", "openspec_instructions",
                "openspec_read_artifact", "openspec_validate",
                "developer_skills_list", "developer_skill_read",
                "dev_workspace_context", "workspace_metadata_status", "dev_git_status", "dev_read_file", "dev_test_profiles",
                "dev_publish_preview", "dev_publish_export", "dev_tasks", "dev_task_search",
                "dev_context", "dev_results", "dev_queue",
                "infrastructure_targets", "infrastructure_policy",
            }
            expected_tools.update({
                "host_targets", "host_terminal", "host_sudo", "lab_update_status", "lab_update_preview", "lab_update_apply",
                "lab_update_rollback", "lab_update_history", "host_add", "host_remove",
                "workspace_unregister", "workspace_rename", "project_attach",
                "workspace_repair_preview", "workspace_repair",
                "workspace_store_migration_preview", "workspace_store_migrate",
                "workspace_migration_rollback", "workspace_migration_status",
                "infrastructure_plan", "infrastructure_confirm",
                "infrastructure_recovery", "infrastructure_execute",
                "infrastructure_reconcile",
                "dev_claim", "dev_handoff", "dev_submit_patch", "dev_review", "dev_rebase",
                "dev_record_publication", "dev_publish_local", "dev_task_create", "dev_task_update",
                "dev_task_dependency", "dev_task_complete", "openspec_create_change",
                "openspec_write_artifact", "openspec_archive", "codebase_index",
                "dev_heartbeat", "dev_resume", "dev_complete", "dev_read_file", "dev_publish_preview",
                "project_git_inspect", "project_git_branches", "project_git_history",
                "project_git_remotes", "project_git_validate", "project_git_compare",
                "project_git_merge_preview", "project_git_merge_apply",
                "project_import", "project_move", "dev_session_open",
                "documents_collections", "documents_list", "documents_read",
            })
            if names != expected_tools:
                raise RuntimeError(f"unexpected MCP tool surface: {sorted(names)}")

            status_result = await session.call_tool("lab_status", arguments={})
            if status_result.is_error:
                raise RuntimeError("lab_status failed over the canonical MCP endpoint")
            status = unwrap(status_result)
            expected_status = {
                "mcp_interface_version": 16,
                "core_status": "ready",
                "state_status": "ready",
                "developer_component_count": 4,
                "installed_developer_component_count": 3,
                "component_integrity_status": "verified",
                "agent_side_developer_component_count": 1,
                "registered_workspace_count": 0,
            }
            for key, expected in expected_status.items():
                if status.get(key) != expected:
                    raise RuntimeError(f"lab_status {key} mismatch: {status}")

            components_result = await session.call_tool("developer_components", arguments={})
            if components_result.is_error:
                raise RuntimeError("developer_components failed over the canonical MCP endpoint")
            components = unwrap(components_result)
            if not isinstance(components, list) or len(components) != 4:
                raise RuntimeError(f"unexpected Developer inventory: {components}")
            # Every component carries a verifiable identity over MCP: installed
            # binaries match their receipt digests and the vendored Superpowers
            # skills match the pinned commit's blob SHAs.
            if any(item.get("integrity_verified") is not True for item in components):
                raise RuntimeError("MCP inventory must report verified integrity for every component")

            expected_installed = {"beads", "openspec", "codebase-memory"}
            installed = {item["id"] for item in components if item["installed"]}
            if installed != expected_installed:
                raise RuntimeError(f"installed component set mismatch: {installed}")
            for item in components:
                if item["id"] in expected_installed:
                    binary = Path(item["binary"])
                    if container_mode:
                        if not binary.is_absolute() or not binary.is_relative_to(
                            Path("/opt/mcp-lab/components")
                        ):
                            raise RuntimeError(f"inventory returned a non-bundled binary path: {binary}")
                    else:
                        binary = binary.resolve()
                        if (
                            not binary.is_relative_to(root)
                            or not binary.is_file()
                            or not os.access(binary, os.X_OK)
                        ):
                            raise RuntimeError(f"inventory returned an unsafe/non-executable binary: {binary}")
                elif item["id"] == "superpowers":
                    if item["installation_model"] != "agent-side" or item["installed"]:
                        raise RuntimeError("Superpowers must remain an agent-side integration")

            workspaces = await session.call_tool("workspace_list", arguments={})
            if workspaces.is_error or unwrap(workspaces):
                raise RuntimeError(f"fresh CI workspace registry should be empty: {unwrap(workspaces)}")

            projects = await session.call_tool("project_list", arguments={})
            if projects.is_error or unwrap(projects):
                raise RuntimeError(f"fresh CI project registry should be empty: {unwrap(projects)}")

            unknown_search = await session.call_tool(
                "codebase_search",
                arguments={
                    "workspace_id": "unknown-workspace",
                    "query": "main",
                    "coverage_paths": ["src/main.py"],
                    "limit": 5,
                },
            )
            if not unknown_search.is_error:
                raise RuntimeError("codebase_search accepted an unregistered workspace")
            unknown_trace = await session.call_tool(
                "codebase_trace",
                arguments={
                    "workspace_id": "unknown-workspace",
                    "function_name": "main",
                    "coverage_paths": ["src/main.py"],
                    "direction": "inbound",
                    "depth": 2,
                    "limit": 10,
                },
            )
            if not unknown_trace.is_error:
                raise RuntimeError("codebase_trace accepted an unregistered workspace")

    print(
        "MCP Lab canonical STDIO: "
        f"{len(expected_tools)} tools, three installed candidates, "
        "one agent-side integration: PASS"
    )


if __name__ == "__main__":
    asyncio.run(main())
