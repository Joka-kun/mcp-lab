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
            expected_status = {
                "core_status": "ready",
                "state_status": "ready",
                "developer_component_count": 4,
                "installed_developer_component_count": 3,
                "agent_side_developer_component_count": 1,
                "registered_workspace_count": 0,
            }
            for key, expected in expected_status.items():
                if status.get(key) != expected:
                    raise RuntimeError(f"lab_status {key} mismatch: {status}")
            if status.get("component_integrity_status") != "not_checked":
                raise RuntimeError("lab_status must disclose that summary binary integrity was not checked")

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
            if any(item.get("integrity_verified") is not False for item in components):
                raise RuntimeError("fast MCP component inventory must report integrity_verified=false")
            for item in components:
                if item["id"] in expected_installed:
                    binary = Path(item["binary"]).resolve()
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

    print("MCP Lab canonical STDIO: six tools, three installed candidates, one agent-side integration: PASS")


if __name__ == "__main__":
    asyncio.run(main())
