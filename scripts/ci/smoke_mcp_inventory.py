from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def unwrap(result: Any) -> Any:
    data = result.structured_content or {}
    return data.get("result", data) if isinstance(data, dict) else data


async def main() -> None:
    root = Path(os.environ["MCP_LAB_ROOT"]).expanduser().resolve()
    env = os.environ.copy()
    params = StdioServerParameters(
        command="mcp-lab",
        args=["--root", str(root), "server", "run"],
        env=env,
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            required_tools = {"lab_status", "developer_components"}
            optional_workspace_tools = {"workspace_list", "workspace_register"}
            if not required_tools.issubset(names) or not names.issubset(
                required_tools | optional_workspace_tools
            ):
                raise RuntimeError(f"unexpected MCP tool surface: {sorted(names)}")
            workspace_tools = names & optional_workspace_tools
            if workspace_tools and workspace_tools != optional_workspace_tools:
                raise RuntimeError(f"incomplete workspace tool surface: {sorted(workspace_tools)}")

            status_result = await session.call_tool("lab_status", arguments={})
            if status_result.is_error:
                raise RuntimeError("lab_status failed over the canonical MCP endpoint")
            status = unwrap(status_result)
            if status.get("product") != "MCP Lab" or status.get("core_status") != "ready":
                raise RuntimeError(f"MCP Lab Core is not ready: {status}")
            if status.get("developer_component_count") != 4:
                raise RuntimeError(f"expected four mandatory Developer components, got: {status}")
            if status.get("state_status") not in (None, "ready"):
                raise RuntimeError(f"MCP Lab local state is not ready: {status}")
            if status.get("registered_workspace_count", 0) != 0:
                raise RuntimeError(f"CI workspace state must start empty: {status}")

            components_result = await session.call_tool("developer_components", arguments={})
            if components_result.is_error:
                raise RuntimeError("developer_components failed over the canonical MCP endpoint")
            components = unwrap(components_result)
            expected_components = {"beads", "openspec", "codebase-memory", "superpowers"}
            if not isinstance(components, list) or {item.get("id") for item in components} != expected_components:
                raise RuntimeError(f"unexpected Developer inventory: {components}")
            for item in components:
                if item.get("status") != "candidate":
                    raise RuntimeError(f"unqualified upstream must remain a candidate: {item}")
                if item.get("qualification") not in {"pending", "partial", "qualified"}:
                    raise RuntimeError(f"invalid qualification state: {item}")

            if "workspace_list" in names:
                workspace_result = await session.call_tool("workspace_list", arguments={})
                if workspace_result.is_error:
                    raise RuntimeError("workspace_list failed over the canonical MCP endpoint")
                workspaces = unwrap(workspace_result)
                if workspaces != []:
                    raise RuntimeError(f"CI workspace registry must start empty: {workspaces}")

    print("MCP Lab post-bootstrap MCP STDIO smoke: Core, four Developer components and local state: PASS")


if __name__ == "__main__":
    asyncio.run(main())
