from __future__ import annotations
from tests.helpers import git

import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from mcp_lab._process import ProcessResult, ProcessRunnerError

REPO_ROOT = Path(__file__).resolve().parents[1]
REVIEWER = REPO_ROOT / "scripts" / "review" / "mcp-lab-review"

_FAILING_PATCH = """diff --git a/tests/test_fail.py b/tests/test_fail.py
new file mode 100644
--- /dev/null
+++ b/tests/test_fail.py
@@ -0,0 +1,6 @@
+import unittest
+
+
+class FailTest(unittest.TestCase):
+    def test_fail(self):
+        self.assertFalse(True)
"""

_PASSING_PATCH = """diff --git a/tests/test_ok_extra.py b/tests/test_ok_extra.py
new file mode 100644
--- /dev/null
+++ b/tests/test_ok_extra.py
@@ -0,0 +1,6 @@
+import unittest
+
+
+class OkExtraTest(unittest.TestCase):
+    def test_ok(self):
+        self.assertTrue(True)
"""


class ReviewerScriptTests(unittest.TestCase):
    def test_review_budget_reads_bounded_environment_setting(self):
        reviewer = runpy.run_path(str(REVIEWER))
        for value in ("1", "885", "3600"):
            with self.subTest(value=value), patch.dict(os.environ, {"MCP_LAB_REVIEW_BUDGET_SECONDS": value}):
                self.assertEqual(reviewer["_review_budget"](), int(value))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(reviewer["_review_budget"](), 180)
        for value in ("0", "3601", "invalid"):
            with self.subTest(value=value), patch.dict(os.environ, {"MCP_LAB_REVIEW_BUDGET_SECONDS": value}):
                with self.assertRaises((ValueError, RuntimeError)):
                    reviewer["_review_budget"]()

    def test_suite_timeout_reserves_budget_and_clamps_at_zero(self):
        reviewer = runpy.run_path(str(REVIEWER))
        suite_timeout = reviewer["_suite_timeout"]
        for budget in (885, 165, 5):
            for elapsed in (0, 3):
                expected = max(0, budget - min(10, budget / 5) - elapsed)
                with self.subTest(budget=budget, elapsed=elapsed):
                    self.assertEqual(suite_timeout(budget, elapsed), expected)
        self.assertEqual(suite_timeout(5, 10), 0)

    def _run_budgeted_reviewer(self, instants, *, failure=None):
        reviewer = runpy.run_path(str(REVIEWER))
        with tempfile.TemporaryDirectory() as temporary:
            patch_file = Path(temporary) / "candidate.patch"
            patch_file.write_text("verified patch")
            check_file = Path(temporary) / "check.json"
            check_file.write_text(json.dumps([sys.executable, "-m", "unittest"]))
            environment = {
                "MCP_LAB_REVIEW_BUDGET_SECONDS": "885",
                "MCP_LAB_PATCH_FILE": str(patch_file),
                "MCP_LAB_CHECK_FILE": str(check_file),
            }
            git = subprocess.CompletedProcess(["git"], 0, "", "")
            suite = Mock(return_value=ProcessResult(0, "passed", ""), side_effect=failure)
            output, errors = StringIO(), StringIO()
            with (
                patch.dict(os.environ, environment),
                patch("subprocess.run", return_value=git) as run,
                patch.dict(reviewer["main"].__globals__, {"run_bounded_process": suite}),
                patch("time.monotonic", side_effect=instants),
                redirect_stdout(output), redirect_stderr(errors),
            ):
                result = reviewer["main"]()
            return result, run, suite, output.getvalue(), errors.getvalue()

    def test_worker_budget_and_elapsed_time_reach_recorded_suite_timeout(self):
        result, run, suite, output, errors = self._run_budgeted_reviewer([100, 100, 107])
        self.assertEqual(result, 0, errors)
        run.assert_called_once()
        suite.assert_called_once()
        self.assertEqual(suite.call_args.kwargs["timeout_seconds"], 868)
        self.assertEqual(suite.call_args.kwargs["max_stream_output_bytes"], 8192)
        self.assertTrue(suite.call_args.kwargs["capture_tail"])
        self.assertEqual(json.loads(output)["decision"], "approved")

    def test_expired_review_budget_prevents_recorded_suite_from_starting(self):
        result, run, suite, output, errors = self._run_budgeted_reviewer([100, 100, 1000])
        self.assertNotEqual(result, 0)
        run.assert_called_once()
        suite.assert_not_called()
        self.assertIn("budget exhausted before recorded check", errors)
        self.assertEqual(output, "")

    def test_suite_supervision_failure_is_not_a_candidate_verdict(self):
        failure = ProcessRunnerError("test deadline", kind="timeout")
        result, _, suite, output, errors = self._run_budgeted_reviewer([100, 100, 107], failure=failure)
        suite.assert_called_once()
        self.assertNotEqual(result, 0)
        self.assertIn("timeout", errors)
        self.assertEqual(output, "")

    def setUp(self):
        self.assertTrue(REVIEWER.is_file(), "reviewer script is missing")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        tests = self.repo / "tests"
        tests.mkdir()
        (tests / "test_sample.py").write_text(
            "import unittest\n"
            "\n"
            "\n"
            "class SampleTest(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        self.assertTrue(True)\n"
        )
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=Reviewer", "-c", "user.email=rev@example.test",
                 "commit", "-qm", "base")
        self.patch = self.repo / "candidate.patch"

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, capture_output=True, text=True, timeout=30,
        )

    def run_reviewer(self, patch_applied: bool, patch: str | None = _FAILING_PATCH, *, check=None, include_check=True):
        if patch is not None:
            self.patch.write_text(patch)
        environment = dict(os.environ)
        # Exercise the checkout's shared process runner when tests run outside an installed image.
        environment["PYTHONPATH"] = str(REPO_ROOT / "src")
        environment.pop("MCP_LAB_PATCH_FILE", None)
        environment.pop("MCP_LAB_CHECK_FILE", None)
        if include_check:
            recorded = self.repo / "check.json"
            recorded.write_text(json.dumps(check if check is not None else [
                sys.executable, "-m", "unittest", "discover", "-s", "tests",
            ]))
            environment["MCP_LAB_CHECK_FILE"] = str(recorded)
        if patch_applied:
            applied = self.git("apply", "--", str(self.patch))
            self.assertEqual(applied.returncode, 0, applied.stderr)
            environment["MCP_LAB_PATCH_FILE"] = str(self.patch)
        else:
            environment["MCP_LAB_PATCH_FILE"] = str(self.repo / "missing.patch")
        return subprocess.run(
            [sys.executable, str(REVIEWER)], cwd=self.repo, env=environment,
            capture_output=True, text=True, timeout=120,
        )

    def test_approves_when_suite_passes_on_patched_checkout(self):
        result = self.run_reviewer(patch_applied=True, patch=_PASSING_PATCH)
        self.assertEqual(result.returncode, 0, result.stderr)
        verdict = json.loads(result.stdout)
        self.assertEqual(verdict["decision"], "approved")
        self.assertTrue(verdict["summary"].strip())

    def test_requests_changes_when_suite_fails_on_patched_checkout(self):
        result = self.run_reviewer(patch_applied=True, patch=_FAILING_PATCH)
        self.assertEqual(result.returncode, 0, result.stderr)
        verdict = json.loads(result.stdout)
        self.assertEqual(verdict["decision"], "changes_requested")
        self.assertTrue(verdict["summary"].strip())

    def test_replays_selected_check_instead_of_python_default(self):
        result = self.run_reviewer(patch_applied=True, patch=_FAILING_PATCH,
                                   check=[sys.executable, "-c", "print('custom check ran')"])
        self.assertEqual(result.returncode, 0, result.stderr)
        verdict = json.loads(result.stdout)
        self.assertEqual(verdict["decision"], "approved")
        self.assertIn("custom check ran", verdict["summary"])

    def test_noisy_check_keeps_bounded_tail_and_verdict(self):
        result = self.run_reviewer(patch_applied=True, patch=_PASSING_PATCH,
                                   check=[sys.executable, "-c", "print('x'*200000); print('end-of-check')"])
        self.assertEqual(result.returncode, 0, result.stderr)
        verdict = json.loads(result.stdout)
        self.assertEqual(verdict["decision"], "approved")
        self.assertIn("end-of-check", verdict["summary"])
        self.assertLess(len(verdict["summary"]), 4200)

    def test_selected_check_failure_is_not_masked_by_passing_python_suite(self):
        result = self.run_reviewer(patch_applied=True, patch=_PASSING_PATCH,
                                   check=[sys.executable, "-c", "raise SystemExit(7)"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "changes_requested")

    def test_missing_check_fails_closed(self):
        result = self.run_reviewer(patch_applied=True, patch=_PASSING_PATCH, include_check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")

    def test_shell_check_is_refused(self):
        result = self.run_reviewer(patch_applied=True, patch=_PASSING_PATCH,
                                   check=["/bin/sh", "-c", "exit 0"])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")

    def test_fails_closed_when_patch_is_not_applied(self):
        result = self.run_reviewer(patch_applied=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")

    def test_fails_closed_when_patch_file_is_missing(self):
        result = self.run_reviewer(patch_applied=False, patch=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()