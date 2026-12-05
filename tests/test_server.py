from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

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
            with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": state_dir}, clear=False):
                async with Client(create_server()) as client:
                    listed = await client.list_tools()
                    names = {tool.name for tool in listed.tools}
                    self.assertEqual(
                        names,
                        {"lab_status", "developer_components", "workspace_list", "workspace_register", "codebase_index_status", "codebase_search", "codebase_trace"},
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

                    updated_status = await client.call_tool("lab_status", {})
                    self.assertEqual(unwrap_result(updated_status)["registered_workspace_count"], 1)

    async def test_codebase_graph_tools_are_delegated_through_freshness_gate(self):
        with patch("mcp_lab.server.managed_scout_call", new_callable=AsyncMock) as scout:
            scout.side_effect = [
                {"freshness": "fresh", "tool": "search_graph"},
                {"freshness": "fresh", "tool": "trace_path"},
            ]
            with patch.dict(os.environ, {"MCP_LAB_ROOT": str(ROOT)}, clear=False):
                async with Client(create_server()) as client:
                    search = await client.call_tool(
                        "codebase_search",
                        {"workspace_id": "workspace-1", "query": "component_summaries"},
                    )
                    trace = await client.call_tool(
                        "codebase_trace",
                        {"workspace_id": "workspace-1", "function_name": "component_summaries"},
                    )

        self.assertFalse(search.is_error)
        self.assertFalse(trace.is_error)
        self.assertEqual(
            scout.await_args_list[0].args,
            (ROOT, "workspace-1", "search_graph", {"query": "component_summaries", "limit": 5}),
        )
        self.assertEqual(
            scout.await_args_list[1].args,
            (
                ROOT, "workspace-1", "trace_path",
                {
                    "function_name": "component_summaries", "direction": "inbound",
                    "depth": 3, "limit": 20,
                },
            ),
        )

    async def test_codebase_index_status_uses_only_registered_workspace_id(self):
        expected = {"status": "stale", "fresh": False, "reasons": ["git_revision_mismatch"]}
        with patch("mcp_lab.server.index_status", return_value=expected) as status:
            with patch.dict(os.environ, {"MCP_LAB_ROOT": str(ROOT)}, clear=False):
                async with Client(create_server()) as client:
                    result = await client.call_tool(
                        "codebase_index_status", {"workspace_id": "workspace-1"},
                    )
        self.assertEqual(unwrap_result(result), expected)
        status.assert_called_once_with(ROOT, "workspace-1")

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
                        {"lab_status", "developer_components", "workspace_list", "workspace_register", "codebase_index_status", "codebase_search", "codebase_trace"},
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
