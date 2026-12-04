"""Canonical MCP Lab server. Keep the public tool surface intentionally small."""
from __future__ import annotations

from pydantic import BaseModel
from mcp.server import MCPServer

from mcp_lab import __version__
from mcp_lab.components import component_summaries


class LabStatus(BaseModel):
    product: str
    version: str
    core_status: str
    product_stage: str
    developer_profile_status: str
    developer_component_count: int
    qualified_developer_component_count: int


class DeveloperComponent(BaseModel):
    id: str
    name: str
    version: str
    integration: str
    status: str
    qualification: str


def lab_status_snapshot() -> LabStatus:
    """Build the canonical status snapshot shared by MCP and the local CLI."""
    components = component_summaries()
    qualified = sum(item["qualification"] == "qualified" for item in components)
    return LabStatus(
        product="MCP Lab",
        version=__version__,
        core_status="ready",
        product_stage="foundation",
        developer_profile_status="pending" if qualified != len(components) else "qualified",
        developer_component_count=len(components),
        qualified_developer_component_count=qualified,
    )


def create_server() -> MCPServer:
    server = MCPServer(
        "MCP Lab",
        instructions=(
            "MCP Lab is a self-hosted AI developer and infrastructure platform. "
            "The current Core exposes read-only product and component status. "
            "A component marked candidate or pending is not installed or qualified."
        ),
    )

    @server.tool()
    def lab_status() -> LabStatus:
        """Return the verified status of the MCP Lab Core and Developer profile."""
        return lab_status_snapshot()

    @server.tool()
    def developer_components() -> list[DeveloperComponent]:
        """List the four mandatory upstream Developer Ecosystem components and qualification state."""
        return [DeveloperComponent(**item) for item in component_summaries()]

    return server


def main() -> None:
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
