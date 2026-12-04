"""Canonical MCP Lab server. Keep the public tool surface intentionally small."""
from __future__ import annotations

from pydantic import BaseModel
from mcp.server import MCPServer

from mcp_lab.artifacts import component_inventory
from mcp_lab.status import current_project_root, lab_status_snapshot as _lab_status_snapshot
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


def _workspace_info(workspace: Workspace) -> WorkspaceInfo:
    return WorkspaceInfo(
        id=workspace.id,
        name=workspace.name,
        path=workspace.path,
        created_at=workspace.created_at,
    )


def lab_status_snapshot() -> LabStatus:
    """Return the typed MCP status model while the CLI uses the lightweight dict snapshot."""
    return LabStatus(**_lab_status_snapshot())


def create_server() -> MCPServer:
    server = MCPServer(
        "MCP Lab",
        instructions=(
            "MCP Lab is a standalone self-hosted AI developer and infrastructure platform. "
            "It owns its local state and workspace registry; it does not depend on an installed "
            "Home Lab or external project registry. Workspace registration is explicit: "
            "MCP Lab never scans the host or reads project files when registering a workspace. "
            "A component marked candidate or pending is not installed or qualified."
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
            for item in component_inventory(current_project_root(), verify_integrity=False)
        ]

    @server.tool()
    def workspace_list() -> list[WorkspaceInfo]:
        """List explicitly registered MCP Lab workspaces; this does not scan the host."""
        return [_workspace_info(item) for item in list_workspaces()]

    @server.tool()
    def workspace_register(name: str, path: str) -> WorkspaceInfo:
        """Register one operator-selected existing absolute directory; no project files are read."""
        return _workspace_info(register_workspace(name, path))

    return server


def main() -> None:
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
