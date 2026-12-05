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
            expected_tools = {
                "lab_status", "developer_components", "workspace_list",
                "workspace_register", "codebase_search", "codebase_trace",
            }
            if names != expected_tools:
                raise RuntimeError(f"unexpected MCP tool surface: {sorted(names)}")

            status_result = await session.call_tool("lab_status", arguments={})
            if status_result.is_error:
                raise RuntimeError("lab_status failed over the canonical MCP endpoint")
            status = unwrap(status_result)
            if status.get("product") != "MCP Lab" or status.get("core_status") != "ready":
                raise RuntimeError(f"MCP Lab Core is not ready: {status}")
            if status.get("developer_component_count") != 4:
                raise RuntimeError(f"expected four Developer components, got: {status}")
            if (
                status.get("state_status") != "ready"
                or status.get("registered_workspace_count") != 0
            ):
                raise RuntimeError(f"unexpected initial MCP Lab state: {status}")

            components_result = await session.call_tool("developer_components", arguments={})
            if components_result.is_error:
                raise RuntimeError("developer_components failed over the canonical MCP endpoint")
            components = unwrap(components_result)
            if not isinstance(components, list) or len(components) != 4:
                raise RuntimeError(f"unexpected Developer inventory: {components}")

            expected_installed = {"beads", "openspec", "codebase-memory"}
            installed = {item["id"] for item in components if item["installed"]}
            if installed != expected_installed:
                raise RuntimeError(f"installed component set mismatch: {installed}")
            for item in components:
                if item["id"] in expected_installed:
                    binary = Path(item["binary"])
                    if not binary.is_file() or not os.access(binary, os.X_OK):
                        raise RuntimeError(f"inventory returned a missing/non-executable binary: {binary}")
                elif item["id"] == "superpowers":
                    if item["installation_model"] != "agent-side" or item["installed"]:
                        raise RuntimeError("Superpowers must remain an agent-side integration")

    print("MCP Lab post-bootstrap MCP inventory: six-tool Core and four Developer components: PASS")


if __name__ == "__main__":
    asyncio.run(main())
