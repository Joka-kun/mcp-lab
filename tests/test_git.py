"""Unit tests for the bounded local Git wrapper."""
from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import git as git_module
from mcp_lab._process import ProcessResult


class RunGitTests(unittest.TestCase):
    def test_success_trims_trailing_newline(self):
        with patch("mcp_lab.git.shutil.which", return_value="/usr/bin/git"), \
             patch("mcp_lab.git.run_bounded_process",
                   return_value=ProcessResult(0, "output\n", "")) as run:
            self.assertEqual(git_module.run_git(Path("/cwd"), Path("/home"), "status"), "output")
        argv = run.call_args.args[0]
        self.assertEqual(argv[:4], ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-c"])

    def test_exact_text_preserves_newline_and_checks_truncation(self):
        with patch("mcp_lab.git.shutil.which", return_value="/usr/bin/git"), \
             patch("mcp_lab.git.run_bounded_process",
                   return_value=ProcessResult(0, "exact\n", "", stdout_truncated=True)):
            with self.assertRaisesRegex(ValueError, "incomplete exact output"):
                git_module.run_git(Path("/cwd"), Path("/home"), "log", exact_text=True)

    def test_failure_raises_with_stderr(self):
        with patch("mcp_lab.git.shutil.which", return_value="/usr/bin/git"), \
             patch("mcp_lab.git.run_bounded_process",
                   return_value=ProcessResult(1, "", "fatal: boom")):
            with self.assertRaisesRegex(RuntimeError, "Git status failed"):
                git_module.run_git(Path("/cwd"), Path("/home"), "status")

    def test_missing_git_raises_value_error(self):
        with patch("mcp_lab.git.shutil.which", return_value=None):
            with self.assertRaisesRegex(ValueError, "Git is required"):
                git_module.run_git(Path("/cwd"), Path("/home"), "status")


if __name__ == "__main__":
    unittest.main()