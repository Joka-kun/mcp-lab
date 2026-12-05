"""Canonical MCP Lab server. Keep the public tool surface intentionally small."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel
from mcp.server import MCPServer

from mcp_lab import __version__
from mcp_lab.artifacts import component_inventory
from mcp_lab.codebase import (
    codebase_file_outline as run_codebase_file_outline,
    codebase_search as run_codebase_search,
    codebase_snippet as run_codebase_snippet,
    codebase_trace as run_codebase_trace,
)
from mcp_lab.state import Workspace, list_workspaces, register_workspace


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


class CodebaseGraphResult(BaseModel):
    workspace_id: str
    project_id: str
    git_head_sha: str
    verified_paths: list[str]
    graph_result: dict[str, Any]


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
            "A component marked candidate or pending is not installed or qualified. "
            "Codebase graph tools require a registered workspace and a fresh MCP Lab receipt. "
            "Every source path returned by graph search, trace or snippet is checked against "
            "the exact Git revision and Codebase Memory coverage before evidence is returned. "
            "Only the read-only scout profile is exposed; indexing and maintenance remain local CLI operations."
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
    def codebase_search(workspace_id: str, query: str, limit: int = 20) -> CodebaseGraphResult:
        """Search a registered workspace graph; stale or uncovered source evidence is rejected."""
        return CodebaseGraphResult(**run_codebase_search(
            _current_project_root(), workspace_id, query, limit=limit
        ))

    @server.tool()
    def codebase_trace(
        workspace_id: str,
        function_name: str,
        direction: Literal["inbound", "outbound", "both"] = "both",
        depth: int = 3,
        limit: int = 50,
    ) -> CodebaseGraphResult:
        """Trace a symbol through the graph after checking every returned source path."""
        return CodebaseGraphResult(**run_codebase_trace(
            _current_project_root(), workspace_id, function_name,
            direction=direction, depth=depth, limit=limit,
        ))

    @server.tool()
    def codebase_snippet(
        workspace_id: str,
        qualified_name: str,
        start_line: int | None = None,
        max_lines: int = 200,
    ) -> CodebaseGraphResult:
        """Read a graph-resolved code snippet only when its source file is verified current."""
        return CodebaseGraphResult(**run_codebase_snippet(
            _current_project_root(), workspace_id, qualified_name,
            start_line=start_line, max_lines=max_lines,
        ))

    @server.tool()
    def codebase_file_outline(
        workspace_id: str,
        file_path: str,
        limit: int = 100,
        offset: int = 0,
    ) -> CodebaseGraphResult:
        """Read one explicitly covered source file outline from the current graph."""
        return CodebaseGraphResult(**run_codebase_file_outline(
            _current_project_root(), workspace_id, file_path, limit=limit, offset=offset,
        ))

    return server


def main() -> None:
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
