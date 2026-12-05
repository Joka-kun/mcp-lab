from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from mcp_lab.codebase import (
    CodebaseMemoryError,
    _cbm,
    search_graph,
    trace_path,
)


class CodebaseGraphProxyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.product = self.root / "mcp-lab"
        self.workspace = self.root / "workspace"
        self.product.mkdir()
        self.workspace.mkdir()
        self.binary = self.root / "codebase-memory"
        self.binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.binary.chmod(0o755)
        self.receipt = {
            "project_id": "mcp-lab-0123456789abcdef",
            "git_head_sha": "a" * 40,
            "indexed_at": "2026-12-05T00:00:00Z",
        }

    def tearDown(self):
        self.temporary.cleanup()

    @patch("mcp_lab.codebase._require_fresh_index_context")
    @patch("mcp_lab.codebase._env", return_value={"PATH": "/usr/bin"})
    @patch("mcp_lab.codebase._cbm", return_value='{"matches":[{"symbol":"component_summaries"}]}')
    def test_search_graph_uses_scout_profile_and_attaches_revision(
        self, cbm, env, fresh_context
    ):
        fresh_context.return_value = (self.product, self.workspace, self.receipt, self.binary)
        result = search_graph(self.product, "workspace-1", "component_summaries", limit=3)
        self.assertEqual(result["workspace_id"], "workspace-1")
        self.assertEqual(result["git_head_sha"], "a" * 40)
        self.assertEqual(result["indexed_at"], self.receipt["indexed_at"])
        self.assertEqual(result["results"]["matches"][0]["symbol"], "component_summaries")
        cbm.assert_called_once_with(
            self.binary,
            self.workspace,
            {"PATH": "/usr/bin"},
            "search_graph",
            {
                "project": self.receipt["project_id"],
                "query": "component_summaries",
                "limit": 3,
                "format": "json",
            },
            profile="scout",
        )

    @patch("mcp_lab.codebase._require_fresh_index_context")
    @patch("mcp_lab.codebase._env", return_value={"PATH": "/usr/bin"})
    @patch("mcp_lab.codebase._cbm", return_value='{"paths":[{"function":"component_summaries"}]}')
    def test_trace_path_uses_bounded_scout_arguments(self, cbm, env, fresh_context):
        fresh_context.return_value = (self.product, self.workspace, self.receipt, self.binary)
        result = trace_path(
            self.product,
            "workspace-1",
            "component_summaries",
            direction="both",
            depth=4,
            limit=12,
        )
        self.assertEqual(result["results"]["paths"][0]["function"], "component_summaries")
        self.assertEqual(
            cbm.call_args.args[4],
            {
                "project": self.receipt["project_id"],
                "function_name": "component_summaries",
                "direction": "both",
                "depth": 4,
                "limit": 12,
            },
        )
        self.assertEqual(cbm.call_args.kwargs["profile"], "scout")

    @patch("mcp_lab.codebase._require_fresh_index_context")
    @patch("mcp_lab.codebase._cbm")
    def test_stale_receipt_fails_before_graph_process(self, cbm, fresh_context):
        fresh_context.side_effect = CodebaseMemoryError(
            "Codebase Memory evidence is stale: working_tree_dirty"
        )
        with self.assertRaisesRegex(CodebaseMemoryError, "working_tree_dirty"):
            search_graph(self.product, "workspace-1", "anything")
        cbm.assert_not_called()

    def test_search_rejects_empty_or_unbounded_queries(self):
        for query in ("", " " * 501, "x" * 501, "\x00"):
            with self.subTest(query_length=len(query)), self.assertRaises(CodebaseMemoryError):
                search_graph(self.product, "workspace-1", query)

    def test_trace_rejects_unsafe_parameters(self):
        invalid = (
            {"direction": "sideways"},
            {"depth": 0},
            {"depth": 6},
            {"limit": 0},
            {"limit": 51},
        )
        for options in invalid:
            with self.subTest(options=options), self.assertRaises(CodebaseMemoryError):
                trace_path(self.product, "workspace-1", "component_summaries", **options)

    @patch("mcp_lab.codebase._run", return_value='{"structuredContent":{"result":{"ok":true}}}')
    def test_scout_profile_is_fixed_and_read_only(self, run):
        result = _cbm(
            self.binary,
            self.workspace,
            {"PATH": "/usr/bin"},
            "search_graph",
            {"project": self.receipt["project_id"], "query": "x", "limit": 1},
            profile="scout",
        )
        self.assertEqual(result, '{"ok": true}')
        argv = run.call_args.args[0]
        self.assertIn("--tool-profile=scout", argv)
        self.assertNotIn("--tool-profile=all", argv)

    def test_scout_profile_rejects_maintenance_operations(self):
        with self.assertRaisesRegex(CodebaseMemoryError, "unsupported"):
            _cbm(
                self.binary,
                self.workspace,
                {"PATH": "/usr/bin"},
                "index_repository",
                {},
                profile="scout",
            )


    @patch("mcp_lab.codebase._require_fresh_index_context")
    @patch("mcp_lab.codebase._env", return_value={"PATH": "/usr/bin"})
    @patch("mcp_lab.codebase._cbm", return_value="component_summaries <- caller")
    def test_trace_path_preserves_native_text_results(self, cbm, env, fresh_context):
        fresh_context.return_value = (self.product, self.workspace, self.receipt, self.binary)
        result = trace_path(self.product, "workspace-1", "component_summaries")
        self.assertEqual(result["results"], "component_summaries <- caller")
        self.assertEqual(cbm.call_args.kwargs["profile"], "scout")

if __name__ == "__main__":
    unittest.main()
