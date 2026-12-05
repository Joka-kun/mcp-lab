from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from mcp_lab.cli import main
from mcp_lab.state import register_workspace


_PATCH = """diff --git a/value.txt b/value.txt
--- a/value.txt
+++ b/value.txt
@@ -1 +1 @@
-before
+after
"""


class LocalWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.root / "state")})
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "value.txt").write_text("before\n")
        self.git("add", "value.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.patch = self.root / "candidate.patch"
        self.patch.write_text(_PATCH)
        self.workspace = register_workspace("local", self.repo).id

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True, timeout=10).strip()

    def call(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            code = main(["workflow", *args])
        return code, json.loads(output.getvalue())

    def start(self, check):
        code, result = self.call(
            "start", "--workspace-id", self.workspace, "--request", "Update the value",
            "--check", sys.executable, "-c", check,
        )
        self.assertEqual(code, 0)
        self.assertEqual(result["base_commit"], self.base)
        return result["id"]

    def test_patch_is_verified_on_recorded_base_without_changing_original_worktree(self):
        run_id = self.start("from pathlib import Path; assert Path('value.txt').read_text().strip() == 'after'; print('checked')")
        (self.repo / "value.txt").write_text("operator edit\n")
        code, run = self.call("resume", run_id, "--patch", str(self.patch))
        self.assertEqual(code, 0, run)
        self.assertEqual(run["status"], "verified")
        self.assertEqual(Path(run["result_patch"]).read_text(), _PATCH)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual((self.repo / "value.txt").read_text(), "operator edit\n")
        evidence = Path(run["attempts"][0]["directory"])
        self.assertEqual((evidence / "check.stdout.txt").read_text(), "checked\n")
        config = subprocess.check_output(["git", "remote"], cwd=evidence / "checkout", text=True)
        self.assertEqual(config, "")
        self.assertEqual(self.call("status", run_id)[1], run)

    def test_failed_checks_are_retained_and_do_not_create_a_result(self):
        run_id = self.start("raise SystemExit(4)")
        code, run = self.call("resume", run_id, "--patch", str(self.patch))
        self.assertEqual(code, 1)
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["attempts"][0]["check_exit_code"], 4)
        self.assertNotIn("result_patch", run)
        code, run = self.call("resume", run_id)
        self.assertEqual(code, 1)
        self.assertEqual(len(run["attempts"]), 2)
        code, run = self.call("resume", run_id)
        self.assertEqual((code, len(run["attempts"])), (1, 3))
        stderr = StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(main(["workflow", "resume", run_id]), 1)
        self.assertIn("attempt limit reached", stderr.getvalue())

    def test_interrupted_attempt_can_resume_after_reopening_the_run(self):
        run_id = self.start("print('checked')")
        with patch("mcp_lab.orchestrator._verify", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.call("resume", run_id, "--patch", str(self.patch))
        self.assertEqual(self.call("status", run_id)[1]["status"], "running")
        code, run = self.call("resume", run_id)
        self.assertEqual(code, 0)
        self.assertEqual([attempt["status"] for attempt in run["attempts"]], ["interrupted", "verified"])

    def test_successful_check_that_changes_tracked_files_is_rejected(self):
        run_id = self.start("from pathlib import Path; Path('value.txt').write_text('unexpected')")
        code, run = self.call("resume", run_id, "--patch", str(self.patch))
        self.assertEqual(code, 1)
        self.assertIn("verification changed", run["attempts"][0]["error"])
        self.assertNotIn("result_patch", run)

    def test_explicit_executor_can_read_request_and_emit_patch(self):
        executor = self.root / "mock-executor"
        executor.write_text(
            f"#!{sys.executable}\n"
            "from pathlib import Path\n"
            "import os\n"
            "request = Path(os.environ['MCP_LAB_REQUEST_FILE']).read_text()\n"
            "assert request.strip() == 'Update the value'\n"
            f"print({_PATCH!r}, end='')\n"
        )
        executor.chmod(0o700)
        code, run = self.call(
            "start", "--workspace-id", self.workspace, "--request", "Update the value", "--executor", str(executor),
            "--check", sys.executable, "-c", "from pathlib import Path; assert Path('value.txt').read_text().strip() == 'after'",
        )
        self.assertEqual(code, 0, run)
        self.assertEqual(Path(run["result_patch"]).read_text(), _PATCH)
