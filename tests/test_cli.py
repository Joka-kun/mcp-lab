from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from mcp_lab.cli import main

ROOT = Path(__file__).resolve().parents[1]


class CLITests(unittest.TestCase):
    def run_cli(self, arguments: list[str]) -> tuple[int, str]:
        output = StringIO()
        with patch.dict(os.environ, {"MCP_LAB_ROOT": str(ROOT)}), redirect_stdout(output):
            code = main(arguments)
        return code, output.getvalue()

    def test_status_outputs_canonical_json(self):
        code, output = self.run_cli(["status"])
        payload = json.loads(output)
        self.assertEqual(code, 0)
        self.assertEqual(payload["product"], "MCP Lab")
        self.assertEqual(payload["core_status"], "ready")
        self.assertEqual(payload["developer_component_count"], 4)
        self.assertEqual(payload["installed_developer_component_count"], 0)
        self.assertEqual(payload["agent_side_developer_component_count"], 1)
        self.assertEqual(payload["qualified_developer_component_count"], 0)

    def test_components_list_reports_installation_and_qualification(self):
        code, output = self.run_cli(["components", "list"])
        payload = json.loads(output)
        self.assertEqual(code, 0)
        self.assertEqual(len(payload), 4)
        self.assertEqual(len({item["id"] for item in payload}), 4)
        self.assertTrue(all(item["qualification"] in {"pending", "partial"} for item in payload))
        self.assertTrue(all(item["installed"] is False for item in payload))

    def test_codebase_index_uses_explicit_workspace_and_coverage(self):
        workspace = Path("/tmp/selected-workspace")
        receipt = {"schema_version": 1, "git_head_sha": "a" * 40}
        with patch("mcp_lab.cli.index_workspace", return_value=receipt) as index:
            code, output = self.run_cli([
                "codebase", "index", "--workspace", str(workspace),
                "--mode", "full", "--coverage-path", "src/main.py",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), {"status": "indexed", "receipt": receipt})
        index.assert_called_once_with(
            ROOT, workspace, mode="full", coverage_paths=("src/main.py",)
        )

    def test_codebase_status_requires_fresh_receipt_and_coverage(self):
        stale = {"status": "stale", "fresh": False, "reasons": ["git_revision_mismatch"]}
        with patch("mcp_lab.cli.index_status", return_value=stale):
            code, output = self.run_cli([
                "codebase", "status", "--workspace", str(ROOT),
                "--coverage-path", "src/mcp_lab/components.py", "--require-fresh",
            ])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output), stale)

    def test_codebase_require_fresh_needs_a_coverage_path(self):
        stderr = StringIO()
        with redirect_stderr(stderr):
            code = main(["codebase", "status", "--require-fresh"])
        self.assertEqual(code, 2)
        self.assertIn("--require-fresh needs at least one --coverage-path", stderr.getvalue())

    def test_server_run_starts_canonical_stdio_server(self):
        server = Mock()
        with patch("mcp_lab.cli.create_server", return_value=server):
            code = main(["server", "run"])
        self.assertEqual(code, 0)
        server.run.assert_called_once_with(transport="stdio")

    def test_version_option_reports_installed_version(self):
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            main(["--version"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("0.1.0", output.getvalue())

    def test_mutating_component_commands_require_a_project_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for arguments in (
                ["components", "install", "beads"],
                ["bootstrap", "--profile", "developer"],
            ):
                stderr = StringIO()
                with (
                    patch.dict(os.environ, {}, clear=True),
                    patch("mcp_lab.cli.Path.cwd", return_value=root),
                    redirect_stderr(stderr),
                ):
                    result = main(arguments)
                self.assertEqual(result, 2)
                self.assertIn("requires an MCP Lab checkout or an explicit --root", stderr.getvalue())
                self.assertFalse((root / ".state").exists())


if __name__ == "__main__":
    unittest.main()
