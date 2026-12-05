from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_lab.server import create_server, lab_status_snapshot

ROOT = Path(__file__).resolve().parents[1]


def unwrap_result(result):
    data = result.structured_content or {}
    return data.get("result", data) if isinstance(data, dict) else data


class MCPServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_in_process_initialize_list_and_calls(self):
        with tempfile.TemporaryDirectory() as state_dir, tempfile.TemporaryDirectory() as workspace:
            with patch.dict(
                os.environ,
                {"MCP_LAB_ROOT": str(ROOT), "MCP_LAB_STATE_DIR": state_dir},
                clear=False,
            ):
                async with Client(create_server()) as client:
                    listed = await client.list_tools()
                    names = {tool.name for tool in listed.tools}
                    self.assertEqual(
                        names,
                        {
                            "lab_status",
                            "developer_components",
                            "codebase_search_graph",
                            "codebase_trace_path",
                            "workspace_list",
                            "workspace_register",
                        },
                    )

                    status = await client.call_tool("lab_status", {})
                    self.assertIsNotNone(status.structured_content)
                    status_data = unwrap_result(status)
                    self.assertEqual(status_data["core_status"], "ready")
                    self.assertEqual(status_data["state_status"], "ready")
                    self.assertEqual(status_data["developer_component_count"], 4)
                    self.assertEqual(status_data["qualified_developer_component_count"], 0)
                    self.assertEqual(status_data["registered_workspace_count"], 0)

                    components = await client.call_tool("developer_components", {})
                    self.assertIsNotNone(components.structured_content)
                    component_data = unwrap_result(components)
                    self.assertEqual(len(component_data), 4)
                    self.assertTrue(all(item["installed"] is False for item in component_data))
                    self.assertTrue(all(item["integrity_verified"] is False for item in component_data))

                    registered = await client.call_tool(
                        "workspace_register",
                        {"name": "example", "path": workspace},
                    )
                    self.assertIsNotNone(registered.structured_content)
                    workspace_data = unwrap_result(registered)
                    self.assertEqual(workspace_data["name"], "example")
                    self.assertEqual(workspace_data["path"], str(Path(workspace).resolve()))

                    workspaces = await client.call_tool("workspace_list", {})
                    self.assertEqual(len(unwrap_result(workspaces)), 1)

                    with patch(
                        "mcp_lab.codebase.search_graph",
                        return_value={"results": [{"symbol": "component_summaries"}]},
                    ) as search_graph:
                        graph = await client.call_tool(
                            "codebase_search_graph",
                            {
                                "workspace_id": workspace_data["id"],
                                "query": "component_summaries",
                                "limit": 3,
                            },
                        )
                    self.assertEqual(
                        unwrap_result(graph)["results"][0]["symbol"],
                        "component_summaries",
                    )
                    search_graph.assert_called_once_with(
                        ROOT,
                        workspace_data["id"],
                        "component_summaries",
                        limit=3,
                    )

                    with patch(
                        "mcp_lab.codebase.trace_path",
                        return_value={"results": [{"function": "component_summaries"}]},
                    ) as trace_path:
                        trace = await client.call_tool(
                            "codebase_trace_path",
                            {
                                "workspace_id": workspace_data["id"],
                                "function_name": "component_summaries",
                                "direction": "inbound",
                                "depth": 2,
                                "limit": 8,
                            },
                        )
                    self.assertEqual(
                        unwrap_result(trace)["results"][0]["function"],
                        "component_summaries",
                    )
                    trace_path.assert_called_once_with(
                        ROOT,
                        workspace_data["id"],
                        "component_summaries",
                        direction="inbound",
                        depth=2,
                        limit=8,
                    )

                    updated_status = await client.call_tool("lab_status", {})
                    self.assertEqual(unwrap_result(updated_status)["registered_workspace_count"], 1)

    def test_status_snapshot_uses_fast_receipt_inventory(self):
        with tempfile.TemporaryDirectory() as state_dir:
            with patch.dict(
                os.environ,
                {"MCP_LAB_ROOT": str(ROOT), "MCP_LAB_STATE_DIR": state_dir},
                clear=False,
            ):
                with patch("mcp_lab.server.component_inventory", return_value=[
                    {
                        "qualification": "pending",
                        "installed": False,
                        "installation_model": "project-local",
                    }
                ]) as inventory:
                    lab_status_snapshot()
            inventory.assert_called_once_with(ROOT, verify_integrity=False)

    async def test_real_stdio_initialize_list_and_call(self):
        with tempfile.TemporaryDirectory() as state_dir:
            env = dict(os.environ)
            env["PYTHONPATH"] = str(ROOT / "src")
            env["MCP_LAB_ROOT"] = str(ROOT)
            env["MCP_LAB_STATE_DIR"] = state_dir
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
                    self.assertEqual(
                        names,
                        {
                            "lab_status",
                            "developer_components",
                            "codebase_search_graph",
                            "codebase_trace_path",
                            "workspace_list",
                            "workspace_register",
                        },
                    )
                    result = await session.call_tool("lab_status", arguments={})
                    self.assertIsNotNone(result.structured_content)
                    status = unwrap_result(result)
                    self.assertEqual(status["core_status"], "ready")
                    self.assertEqual(status["state_status"], "ready")
                    self.assertEqual(status["installed_developer_component_count"], 0)
                    self.assertEqual(status["agent_side_developer_component_count"], 1)
                    self.assertEqual(status["registered_workspace_count"], 0)


if __name__ == "__main__":
    unittest.main()
