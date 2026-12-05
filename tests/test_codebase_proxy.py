from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.codebase import CodebaseMemoryError
from mcp_lab.codebase_proxy import codebase_status, search_graph, trace_path


class FakeResult:
    is_error = False
    structured_content = {"result": {"matches": [{"name": "component_summaries"}]}}
    content = []


class FakeClient:
    def __init__(self, result=None):
        self.result = result or FakeResult()
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.result


class CodebaseProxyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.product = Path("/mcp-lab")
        self.workspace_id = "workspace-123"
        self.binary = Path("/mcp-lab/.state/codebase-memory/bin/codebase-memory-mcp")
        self.workspace = Path("/workspaces/project")
        self.env = {"CBM_ALLOWED_ROOT": str(self.workspace)}
        self.project_id = "mcp-lab-0123456789abcdef"
        self.receipt = {
            "git_head_sha": "a" * 40,
            "indexed_at": "2026-12-05T00:00:00Z",
            "index_mode": "fast",
        }
        self.context = (
            self.binary,
            self.workspace,
            self.env,
            self.project_id,
            self.receipt,
        )

    async def test_search_uses_scout_profile_and_verified_project_identity(self):
        client = FakeClient()
        with (
            patch("mcp_lab.codebase_proxy.fresh_scout_context", return_value=self.context) as fresh,
            patch("mcp_lab.codebase_proxy.Client", return_value=client) as client_factory,
        ):
            result = await search_graph(
                self.product,
                self.workspace_id,
                query=" component_summaries ",
                coverage_paths=["src/mcp_lab/components.py"],
                limit=7,
            )

        fresh.assert_called_once_with(
            self.product,
            self.workspace_id,
            coverage_paths=("src/mcp_lab/components.py",),
        )
        params = client_factory.call_args.args[0]
        self.assertEqual(params.command, str(self.binary))
        self.assertEqual(params.args, ["--tool-profile=scout"])
        self.assertEqual(params.cwd, str(self.workspace))
        self.assertEqual(params.env, self.env)
        self.assertEqual(
            client.calls,
            [(
                "search_graph",
                {
                    "project": self.project_id,
                    "query": "component_summaries",
                    "limit": 7,
                    "format": "json",
                },
            )],
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["freshness"]["git_head_sha"], "a" * 40)
        self.assertEqual(result["freshness"]["verified_coverage_paths"], ["src/mcp_lab/components.py"])
        self.assertEqual(result["result"]["matches"][0]["name"], "component_summaries")

    async def test_stale_receipt_blocks_scout_process_start(self):
        with (
            patch(
                "mcp_lab.codebase_proxy.fresh_scout_context",
                side_effect=CodebaseMemoryError("Codebase Memory evidence is stale: git_revision_mismatch"),
            ),
            patch("mcp_lab.codebase_proxy.Client") as client_factory,
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "git_revision_mismatch"):
                await search_graph(
                    self.product,
                    self.workspace_id,
                    query="anything",
                    coverage_paths=["src/main.py"],
                )
        client_factory.assert_not_called()

    async def test_search_rejects_empty_coverage_before_runtime_resolution(self):
        with patch("mcp_lab.codebase_proxy.fresh_scout_context") as fresh:
            with self.assertRaisesRegex(CodebaseMemoryError, "coverage path"):
                await search_graph(
                    self.product,
                    self.workspace_id,
                    query="symbol",
                    coverage_paths=[],
                )
        fresh.assert_not_called()

    async def test_search_rejects_invalid_limits_and_oversized_queries(self):
        with patch("mcp_lab.codebase_proxy.fresh_scout_context") as fresh:
            with self.assertRaisesRegex(CodebaseMemoryError, "search limit"):
                await search_graph(
                    self.product,
                    self.workspace_id,
                    query="symbol",
                    coverage_paths=["src/main.py"],
                    limit=0,
                )
            with self.assertRaisesRegex(CodebaseMemoryError, "characters"):
                await search_graph(
                    self.product,
                    self.workspace_id,
                    query="x" * 2_001,
                    coverage_paths=["src/main.py"],
                )
        fresh.assert_not_called()

    async def test_trace_passes_only_bounded_read_only_arguments(self):
        client = FakeClient()
        with (
            patch("mcp_lab.codebase_proxy.fresh_scout_context", return_value=self.context),
            patch("mcp_lab.codebase_proxy.Client", return_value=client),
        ):
            await trace_path(
                self.product,
                self.workspace_id,
                function_name="component_summaries",
                coverage_paths=["src/mcp_lab/components.py"],
                direction="outbound",
                depth=4,
                limit=25,
            )
        self.assertEqual(
            client.calls,
            [(
                "trace_path",
                {
                    "project": self.project_id,
                    "function_name": "component_summaries",
                    "direction": "outbound",
                    "depth": 4,
                    "limit": 25,
                },
            )],
        )

    async def test_trace_rejects_unsupported_direction_and_unbounded_depth(self):
        with patch("mcp_lab.codebase_proxy.fresh_scout_context") as fresh:
            with self.assertRaisesRegex(CodebaseMemoryError, "direction"):
                await trace_path(
                    self.product,
                    self.workspace_id,
                    function_name="symbol",
                    coverage_paths=["src/main.py"],
                    direction="both",
                )
            with self.assertRaisesRegex(CodebaseMemoryError, "depth"):
                await trace_path(
                    self.product,
                    self.workspace_id,
                    function_name="symbol",
                    coverage_paths=["src/main.py"],
                    depth=99,
                )
        fresh.assert_not_called()

    def test_status_returns_receipt_freshness_without_local_absolute_root(self):
        receipt = {
            "canonical_root": "/private/workspace",
            "git_head_sha": "b" * 40,
            "indexed_at": "2026-12-05T00:00:00Z",
            "index_mode": "fast",
            "coverage": {"src/main.py": "metadata_match"},
        }
        with patch(
            "mcp_lab.codebase_proxy.index_status",
            return_value={"status": "fresh", "fresh": True, "reasons": [], "receipt": receipt},
        ) as check:
            result = codebase_status(
                self.product, self.workspace_id, coverage_paths=["src/main.py"]
            )
        check.assert_called_once_with(
            self.product, self.workspace_id, coverage_paths=("src/main.py",)
        )
        self.assertNotIn("canonical_root", result)
        self.assertEqual(result["git_head_sha"], "b" * 40)
        self.assertEqual(result["verified_coverage_paths"], ["src/main.py"])


if __name__ == "__main__":
    unittest.main()
