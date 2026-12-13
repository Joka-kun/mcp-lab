from __future__ import annotations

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
from unittest.mock import patch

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

    def _run_budgeted_reviewer(self, instants):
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
            suite = subprocess.CompletedProcess([sys.executable], 0, "passed", "")
            output, errors = StringIO(), StringIO()
            with (
                patch.dict(os.environ, environment),
                patch("subprocess.run", side_effect=[git, suite]) as run,
                patch("time.monotonic", side_effect=instants),
                redirect_stdout(output), redirect_stderr(errors),
            ):
                result = reviewer["main"]()
            return result, run, output.getvalue(), errors.getvalue()

    def test_worker_budget_and_elapsed_time_reach_recorded_suite_timeout(self):
        result, run, output, errors = self._run_budgeted_reviewer([100, 100, 107])
        self.assertEqual(result, 0, errors)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[1].kwargs["timeout"], 868)
        self.assertEqual(json.loads(output)["decision"], "approved")

    def test_expired_review_budget_prevents_recorded_suite_from_starting(self):
        result, run, output, errors = self._run_budgeted_reviewer([100, 100, 1000])
        self.assertNotEqual(result, 0)
        self.assertEqual(run.call_count, 1)
        self.assertIn("budget exhausted before recorded check", errors)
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