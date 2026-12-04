from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_lab.server import create_server

ROOT = Path(__file__).resolve().parents[1]


def unwrap_result(result):
    data = result.structured_content or {}
    return data.get("result", data) if isinstance(data, dict) else data


class MCPServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_in_process_initialize_list_and_calls(self):
        async with Client(create_server()) as client:
            listed = await client.list_tools()
            names = {tool.name for tool in listed.tools}
            self.assertEqual(names, {"lab_status", "developer_components"})

            status = await client.call_tool("lab_status", {})
            self.assertIsNotNone(status.structured_content)
            status_data = unwrap_result(status)
            self.assertEqual(status_data["core_status"], "ready")
            self.assertEqual(status_data["developer_component_count"], 4)
            self.assertEqual(status_data["installed_developer_component_count"], 0)
            self.assertEqual(status_data["agent_side_developer_component_count"], 1)
            self.assertEqual(status_data["qualified_developer_component_count"], 0)

            components = await client.call_tool("developer_components", {})
            self.assertIsNotNone(components.structured_content)
            component_data = unwrap_result(components)
            self.assertEqual(len(component_data), 4)
            self.assertTrue(all(item["installed"] is False for item in component_data))
            self.assertTrue(all(item["name"] for item in component_data))
            superpowers = next(item for item in component_data if item["id"] == "superpowers")
            self.assertEqual(superpowers["installation_model"], "agent-side")

    async def test_real_stdio_initialize_list_and_call(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        env["MCP_LAB_ROOT"] = str(ROOT)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_lab.cli", "server", "run"],
            env=env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                names = {tool.name for tool in listed.tools}
                self.assertEqual(names, {"lab_status", "developer_components"})
                result = await session.call_tool("lab_status", arguments={})
                self.assertIsNotNone(result.structured_content)
                self.assertEqual(unwrap_result(result)["core_status"], "ready")


if __name__ == "__main__":
    unittest.main()
