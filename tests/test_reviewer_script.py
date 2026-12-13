from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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