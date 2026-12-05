"""Canonical MCP Lab server. Keep the public tool surface intentionally small."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from mcp.server import MCPServer

from mcp_lab import __version__
from mcp_lab.artifacts import component_inventory
from mcp_lab.codebase import query_graph
from mcp_lab.state import Workspace, get_workspace, list_workspaces, register_workspace


class LabStatus(BaseModel):
    product: str
    version: str
    core_status: str
    state_status: str
    product_stage: str
    developer_profile_status: str
    developer_component_count: int
    installed_developer_component_count: int
    agent_side_developer_component_count: int
    qualified_developer_component_count: int
    registered_workspace_count: int


class DeveloperComponent(BaseModel):
    id: str
    name: str
    version: str
    integration: str
    status: str
    qualification: str
    installed: bool
    integrity_verified: bool
    binary: str | None
    installation_model: str


class WorkspaceInfo(BaseModel):
    id: str
    name: str
    path: str
    created_at: str


def _current_project_root() -> Path:
    return Path(os.environ.get("MCP_LAB_ROOT", Path.cwd())).expanduser()


def _workspace_info(workspace: Workspace) -> WorkspaceInfo:
    return WorkspaceInfo(
        id=workspace.id,
        name=workspace.name,
        path=workspace.path,
        created_at=workspace.created_at,
    )


def lab_status_snapshot() -> LabStatus:
    """Build the canonical status snapshot from the same fast inventory as MCP tools."""
    components = component_inventory(_current_project_root(), verify_integrity=False)
    qualified = sum(item["qualification"] == "qualified" for item in components)
    installed = sum(item["installed"] for item in components)
    agent_side = sum(item["installation_model"] == "agent-side" for item in components)
    try:
        workspace_count = len(list_workspaces())
        state_status = "ready"
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        workspace_count = 0
        state_status = "unavailable"

    return LabStatus(
        product="MCP Lab",
        version=__version__,
        core_status="ready",
        state_status=state_status,
        product_stage="foundation",
        developer_profile_status="pending" if qualified != len(components) else "qualified",
        developer_component_count=len(components),
        installed_developer_component_count=installed,
        agent_side_developer_component_count=agent_side,
        qualified_developer_component_count=qualified,
        registered_workspace_count=workspace_count,
    )


def create_server() -> MCPServer:
    server = MCPServer(
        "MCP Lab",
        instructions=(
            "MCP Lab is a standalone self-hosted AI developer and infrastructure platform. "
            "It owns its local state and workspace registry; it does not depend on an installed "
            "Home Lab or external project registry. Workspace registration is explicit: "
            "MCP Lab never scans the host or reads project files when registering a workspace. "
            "Codebase graph tools are read-only, use the upstream Scout profile, and fail closed "
            "unless the selected registered workspace has a fresh exact-revision receipt and verified "
            "coverage. Trace output is navigation-only; resolve source paths with codebase_search "
            "before citing. A component marked candidate or pending is not installed or qualified."
        ),
    )

    @server.tool()
    def lab_status() -> LabStatus:
        """Return verified Core, local-state, workspace and Developer profile status."""
        return lab_status_snapshot()

    @server.tool()
    def developer_components() -> list[DeveloperComponent]:
        """List upstream Developer components, installation state and qualification evidence."""
        return [
            DeveloperComponent(**item)
            for item in component_inventory(_current_project_root(), verify_integrity=False)
        ]

    @server.tool()
    def workspace_list() -> list[WorkspaceInfo]:
        """List explicitly registered MCP Lab workspaces; this does not scan the host."""
        return [_workspace_info(item) for item in list_workspaces()]

    @server.tool()
    def workspace_register(name: str, path: str) -> WorkspaceInfo:
        """Register one operator-selected existing absolute directory; no project files are read."""
        return _workspace_info(register_workspace(name, path))

    @server.tool()
    def codebase_search(
        workspace_id: str,
        query: str,
        coverage_paths: list[str],
        limit: int = 20,
    ) -> dict[str, Any]:
        """Search the fresh Codebase Memory graph only within receipt-verified files."""
        workspace = get_workspace(workspace_id)
        if workspace is None:
            raise ValueError("workspace is not registered")
        result = query_graph(
            _current_project_root(),
            workspace.id,
            operation="search_graph",
            query=query,
            limit=limit,
            coverage_paths=tuple(coverage_paths),
        )
        return {"workspace_id": workspace.id, "workspace_name": workspace.name, **result}

    @server.tool()
    def codebase_trace(
        workspace_id: str,
        function_name: str,
        coverage_paths: list[str],
        direction: str = "both",
        depth: int = 3,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Trace graph relationships for navigation; resolve source paths with codebase_search before citing."""
        workspace = get_workspace(workspace_id)
        if workspace is None:
            raise ValueError("workspace is not registered")
        result = query_graph(
            _current_project_root(),
            workspace.id,
            operation="trace_path",
            function_name=function_name,
            direction=direction,
            depth=depth,
            limit=limit,
            coverage_paths=tuple(coverage_paths),
        )
        return {"workspace_id": workspace.id, "workspace_name": workspace.name, **result}

    return server


def main() -> None:
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
