from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab._process import ProcessRunnerError
from mcp_lab.workspace_files import WorkspaceFileError, git_status, read_file
from mcp_lab.state import register_workspace


class WorkspaceFileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(self.root / "state")}, clear=False,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.git("init", "-q")
        self.git("config", "user.name", "MCP Lab Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / "source.py").write_text("value = 1\n", encoding="utf-8")
        (self.repo / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        self.git("add", "source.py", ".gitignore")
        self.git("commit", "-qm", "base")
        self.workspace_id = register_workspace("workspace file fixture", self.repo).id

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
        ).stdout.strip()

    def test_reads_committed_file_by_default_and_returns_hash(self):
        result = read_file(self.workspace_id, "source.py")
        self.assertEqual(result["source"], "head")
        self.assertEqual(result["content"], "value = 1\n")
        self.assertEqual(len(result["file_sha256"]), 64)

    def test_reads_modified_and_untracked_files_only_in_explicit_worktree_mode(self):
        (self.repo / "source.py").write_text("value = 2\n", encoding="utf-8")
        (self.repo / "new.py").write_text("print('new')\n", encoding="utf-8")
        head = read_file(self.workspace_id, "source.py")
        modified = read_file(self.workspace_id, "source.py", "worktree")
        untracked = read_file(self.workspace_id, "new.py", "worktree")
        self.assertEqual(head["content"], "value = 1\n")
        self.assertEqual(modified["content"], "value = 2\n")
        self.assertEqual(untracked["content"], "print('new')\n")
        self.assertEqual(modified["source"], "worktree")

    def test_git_status_distinguishes_tracked_and_untracked_changes(self):
        (self.repo / "source.py").write_text("value = 3\n", encoding="utf-8")
        (self.repo / "new.py").write_text("new\n", encoding="utf-8")
        result = git_status(self.workspace_id)
        self.assertFalse(result["clean"])
        states = {item["path"]: item for item in result["changed_files"]}
        self.assertTrue(states["source.py"]["unstaged"])
        self.assertTrue(states["new.py"]["untracked"])
        self.assertEqual(result["head_sha"], self.git("rev-parse", "HEAD"))
        self.assertEqual(result["branch"], self.git("branch", "--show-current"))

    def test_git_status_reports_no_branch_for_detached_head(self):
        head = self.git("rev-parse", "HEAD")
        self.git("checkout", "--detach", "-q", head)
        result = git_status(self.workspace_id)
        self.assertEqual(result["head_sha"], head)
        self.assertIsNone(result["branch"])

    def test_git_status_truncates_only_when_more_than_limit_entries_exist(self):
        for index in range(500):
            (self.repo / f"untracked-{index:03}.txt").write_text("new\\n", encoding="utf-8")
        exact_limit = git_status(self.workspace_id)
        self.assertEqual(len(exact_limit["changed_files"]), 500)
        self.assertFalse(exact_limit["truncated"])

        (self.repo / "untracked-500.txt").write_text("new\\n", encoding="utf-8")
        over_limit = git_status(self.workspace_id)
        self.assertEqual(len(over_limit["changed_files"]), 500)
        self.assertTrue(over_limit["truncated"])

    def test_large_untracked_subtree_returns_explicit_collapsed_status(self):
        nested = self.repo / "generated"
        nested.mkdir()
        for i in range(800):
            (nested / (f"{i:04d}-" + "x" * 100)).touch()
        (self.repo / "source.py").write_text("value = 2\n", encoding="utf-8")
        result = git_status(self.workspace_id)
        self.assertFalse(result["clean"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["status_detail"], "collapsed_untracked")
        by_path = {item["path"]: item for item in result["changed_files"]}
        self.assertTrue(by_path["source.py"]["unstaged"])
        self.assertTrue(by_path["generated/"]["untracked"])

    def test_large_flat_status_never_claims_clean(self):
        for i in range(800):
            (self.repo / (f"{i:04d}-" + "x" * 100)).touch()
        result = git_status(self.workspace_id)
        self.assertEqual(result["status_detail"], "summary_only")
        self.assertTrue(result["truncated"])
        self.assertFalse(result["clean"])
        self.assertEqual(result["changed_files"], [])

    def test_status_does_not_hide_unrelated_git_failures(self):
        from mcp_lab.workspace_files import _status_output
        with patch("mcp_lab.workspace_files._git", side_effect=WorkspaceFileError("denied")) as call:
            with self.assertRaisesRegex(WorkspaceFileError, "denied"):
                _status_output(self.repo)
            self.assertEqual(call.call_count, 1)

    def test_diffstat_only_falls_back_on_output_limit(self):
        from mcp_lab.workspace_files import _diff_stat
        error = WorkspaceFileError("limit")
        error.__cause__ = ProcessRunnerError("total output limit exceeded", kind="output_limit")
        with patch("mcp_lab.workspace_files._git", side_effect=[error, "1 file changed"]) as call:
            self.assertEqual(_diff_stat(self.repo, staged=True), ("1 file changed", True))
            self.assertIn("--cached", call.call_args.args)
            self.assertIn("--shortstat", call.call_args.args)

    def test_ignored_files_are_not_readable(self):
        (self.repo / "ignored.txt").write_text("secret\n", encoding="utf-8")
        with self.assertRaisesRegex(WorkspaceFileError, "not tracked or visible"):
            read_file(self.workspace_id, "ignored.txt", "worktree")

    def test_symlinks_and_hardlinks_are_rejected(self):
        outside = self.root / "outside.txt"
        outside.write_text("outside\n", encoding="utf-8")
        (self.repo / "linked.txt").symlink_to(outside)
        (self.repo / "hardlinked.txt").hardlink_to(outside)
        with self.assertRaisesRegex(WorkspaceFileError, "symlink"):
            read_file(self.workspace_id, "linked.txt", "worktree")
        with self.assertRaisesRegex(WorkspaceFileError, "single-link"):
            read_file(self.workspace_id, "hardlinked.txt", "worktree")

    def test_fifo_paths_are_rejected_without_blocking(self):
        fifo = self.repo / "pipe.txt"
        fifo.write_text("regular placeholder\n", encoding="utf-8")
        self.git("add", "pipe.txt")
        self.git("commit", "-qm", "track FIFO fixture")
        fifo.unlink()
        os.mkfifo(fifo)
        with self.assertRaisesRegex(WorkspaceFileError, "regular"):
            read_file(self.workspace_id, "pipe.txt", "worktree")

    def test_traversal_and_credential_paths_are_rejected(self):
        for path in (
            "../outside.txt", "/etc/passwd", ".beads/metadata.json", ".env",
            "private.pem", ".pem", "credentials/token.txt", "secrets/secret.yaml",
            ".kube/config",
        ):
            with self.subTest(path=path), self.assertRaises(WorkspaceFileError):
                read_file(self.workspace_id, path, "worktree")


if __name__ == "__main__":
    unittest.main()
