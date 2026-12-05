"""Canonical MCP Lab server. Keep the public tool surface intentionally small."""
from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel
from mcp.server import MCPServer

from mcp_lab import __version__
from mcp_lab.artifacts import component_inventory


class LabStatus(BaseModel):
    product: str
    version: str
    core_status: str
    product_stage: str
    developer_profile_status: str
    developer_component_count: int
    installed_developer_component_count: int
    agent_side_developer_component_count: int
    qualified_developer_component_count: int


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


def _current_project_root() -> Path:
    return Path(os.environ.get("MCP_LAB_ROOT", Path.cwd())).expanduser()


def lab_status_snapshot() -> LabStatus:
    """Build the canonical status snapshot from the same inventory as the CLI."""
    components = component_inventory(_current_project_root(), verify_integrity=False)
    qualified = sum(item["qualification"] == "qualified" for item in components)
    installed = sum(item["installed"] for item in components)
    agent_side = sum(item["installation_model"] == "agent-side" for item in components)
    return LabStatus(
        product="MCP Lab",
        version=__version__,
        core_status="ready",
        product_stage="foundation",
        developer_profile_status="pending" if qualified != len(components) else "qualified",
        developer_component_count=len(components),
        installed_developer_component_count=installed,
        agent_side_developer_component_count=agent_side,
        qualified_developer_component_count=qualified,
    )


def create_server() -> MCPServer:
    server = MCPServer(
        "MCP Lab",
        instructions=(
            "MCP Lab is a self-hosted AI developer and infrastructure platform. "
            "The current Core exposes read-only product and component inventory. "
            "Installation is distinct from activation and native qualification."
        ),
    )

    @server.tool()
    def lab_status() -> LabStatus:
        """Return verified Core readiness and Developer component installation counts."""
        return lab_status_snapshot()

    @server.tool()
    def developer_components() -> list[DeveloperComponent]:
        """List upstream Developer components, installation state and qualification evidence."""
        return [
            DeveloperComponent(**item)
            for item in component_inventory(_current_project_root(), verify_integrity=False)
        ]

    return server


def main() -> None:
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
