"""Canonical MCP Lab server. Keep the public tool surface intentionally small."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel
from mcp.server import MCPServer

from mcp_lab.status import current_project_root, lab_status_snapshot as _lab_status_snapshot

if TYPE_CHECKING:
    from mcp_lab.state import Workspace


class LabStatus(BaseModel):
    product: str
    version: str
    core_status: str
    state_status: str
    product_stage: str
    developer_profile_status: str
    developer_component_count: int
    installed_developer_component_count: int
    component_integrity_status: str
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


def _workspace_info(workspace: Workspace) -> WorkspaceInfo:
    return WorkspaceInfo(
        id=workspace.id,
        name=workspace.name,
        path=workspace.path,
        created_at=workspace.created_at,
    )


def lab_status_snapshot() -> LabStatus:
    """Build the typed MCP status model from the shared lightweight snapshot."""
    return LabStatus(**_lab_status_snapshot())


def create_server(*, read_only: bool = False) -> MCPServer:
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
            "before citing. Infrastructure diagnostics are read-only and describe only the current "
            "runtime namespace. Docker inventory requires an explicitly configured SSH context and "
            "never falls back to a local socket. A component marked candidate or pending is not "
            "installed or qualified."
        ),
    )

    @server.tool()
    def lab_status() -> LabStatus:
        """Return Core/workspace status and a lightweight Developer summary without binary digest checks."""
        return lab_status_snapshot()

    @server.tool()
    def developer_components() -> list[DeveloperComponent]:
        """List upstream Developer components, installation state and qualification evidence."""
        from mcp_lab.artifacts import component_inventory

        return [
            DeveloperComponent(**item)
            for item in component_inventory(current_project_root(), verify_integrity=False)
        ]

    @server.tool()
    def host_diagnostics() -> dict[str, Any]:
        """Return bounded, read-only host and network facts for the current runtime namespace."""
        from mcp_lab.infrastructure import host_network_snapshot

        return host_network_snapshot()

    @server.tool()
    def docker_inventory() -> dict[str, Any]:
        """List limited container metadata through an explicitly configured SSH Docker context."""
        from mcp_lab.infrastructure import docker_inventory as read_docker_inventory

        return read_docker_inventory()

    @server.tool()
    def workspace_list() -> list[WorkspaceInfo]:
        """List explicitly registered MCP Lab workspaces; this does not scan the host."""
        from mcp_lab.state import list_workspaces

        return [_workspace_info(item) for item in list_workspaces()]

    if not read_only:
        @server.tool()
        def workspace_register(name: str, path: str) -> WorkspaceInfo:
            """Register one operator-selected existing absolute directory; no project files are read."""
            from mcp_lab.state import register_workspace

            return _workspace_info(register_workspace(name, path))

    @server.tool()
    def codebase_search(
        workspace_id: str,
        query: str,
        coverage_paths: list[str],
        limit: int = 20,
    ) -> dict[str, Any]:
        """Search the fresh Codebase Memory graph only within receipt-verified files."""
        from mcp_lab.codebase import query_graph

        return query_graph(
            current_project_root(),
            workspace_id,
            operation="search_graph",
            query=query,
            limit=limit,
            coverage_paths=tuple(coverage_paths),
        )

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
        from mcp_lab.codebase import query_graph

        return query_graph(
            current_project_root(),
            workspace_id,
            operation="trace_path",
            function_name=function_name,
            direction=direction,
            depth=depth,
            limit=limit,
            coverage_paths=tuple(coverage_paths),
        )

    return server


def main() -> None:
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
