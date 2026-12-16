from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mcp_lab.workspace_files as wf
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

    def test_workspace_file_git_call_counts_are_bounded(self):
        (self.repo / "[new].txt").write_text("new\n", encoding="utf-8")
        cases = (
            (git_status, (), 3),
            (read_file, ("source.py",), 4),
            (read_file, ("source.py", "worktree"), 3),
            (read_file, ("[new].txt", "worktree"), 3),
        )
        for fn, args, limit in cases:
            with self.subTest(fn=fn.__name__, args=args), patch.object(
                wf, "_git", wraps=wf._git,
            ) as calls:
                fn(self.workspace_id, *args)
                self.assertLessEqual(calls.call_count, limit)
                if args and args[-1] == "worktree":
                    self.assertEqual(
                        sum(call.args[1] == "ls-files" for call in calls.call_args_list),
                        1,
                    )

    def test_clean_git_status_skips_diff_stats(self):
        with patch.object(wf, "_diff_stat", wraps=wf._diff_stat) as diff_stat:
            result = git_status(self.workspace_id)

        diff_stat.assert_not_called()
        self.assertEqual(result["unstaged_diff_stat"], "")
        self.assertEqual(result["staged_diff_stat"], "")
        self.assertFalse(result["unstaged_diff_stat_truncated"])
        self.assertFalse(result["staged_diff_stat_truncated"])

    def test_complete_status_only_calculates_nonempty_diff_stats(self):
        for staged, unstaged in ((True, False), (False, True), (True, True)):
            with self.subTest(staged=staged, unstaged=unstaged):
                self.git("reset", "--hard", "HEAD")
                path = self.repo / "source.py"
                if staged:
                    path.write_text("staged\n", encoding="utf-8")
                    self.git("add", "source.py")
                if unstaged:
                    path.write_text("unstaged\n", encoding="utf-8")
                with patch.object(wf, "_diff_stat", wraps=wf._diff_stat) as calls:
                    result = git_status(self.workspace_id)
                self.assertEqual(bool(result["staged_diff_stat"]), staged)
                self.assertEqual(bool(result["unstaged_diff_stat"]), unstaged)
                self.assertEqual(calls.call_count, int(staged) + int(unstaged))
                self.assertFalse(result["staged_diff_stat_truncated"])
                self.assertFalse(result["unstaged_diff_stat_truncated"])

    def test_git_status_preserves_diff_stats_when_listing_is_omitted(self):
        with patch.object(wf, "_status_listing", return_value=("", "omitted")), patch.object(
            wf, "_diff_stat", side_effect=[("unstaged stats", False), ("staged stats", True)],
        ) as diff_stat:
            result = git_status(self.workspace_id)

        self.assertEqual(diff_stat.call_count, 2)
        self.assertEqual(result["unstaged_diff_stat"], "unstaged stats")
        self.assertEqual(result["staged_diff_stat"], "staged stats")
        self.assertFalse(result["unstaged_diff_stat_truncated"])
        self.assertTrue(result["staged_diff_stat_truncated"])

    def test_git_status_detects_head_change_during_collection(self):
        original_git = wf._git

        def changed_head(root, *args, **kwargs):
            if args == ("rev-parse", "HEAD"):
                return "0" * 40
            return original_git(root, *args, **kwargs)

        with patch.object(wf, "_git", side_effect=changed_head):
            for include_diff_stats in (False, True):
                with self.subTest(include_diff_stats=include_diff_stats), self.assertRaisesRegex(
                    WorkspaceFileError, "HEAD changed",
                ):
                    git_status(self.workspace_id, include_diff_stats=include_diff_stats)

    def test_reads_committed_file_by_default_and_returns_hash(self):
        result = read_file(self.workspace_id, "source.py")
        self.assertEqual(result["source"], "head")
        self.assertEqual(result["content"], "value = 1\n")
        self.assertEqual(len(result["file_sha256"]), 64)

    def test_valid_replacement_character_is_preserved_in_head_and_worktree(self):
        content = "literal replacement character: \ufffd\n"
        (self.repo / "source.py").write_text(content, encoding="utf-8")
        self.git("add", "source.py")
        self.git("commit", "-qm", "valid Unicode fixture")
        for revision in ("head", "worktree"):
            with self.subTest(revision=revision):
                self.assertEqual(read_file(self.workspace_id, "source.py", revision)["content"], content)

    def test_invalid_utf8_blob_is_rejected(self):
        (self.repo / "source.py").write_bytes(b"invalid: \xff\n")
        self.git("add", "source.py")
        self.git("commit", "-qm", "invalid UTF-8 fixture")
        for revision in ("head", "worktree"):
            with self.subTest(revision=revision), self.assertRaisesRegex(WorkspaceFileError, "UTF-8"):
                read_file(self.workspace_id, "source.py", revision)

    def test_invalid_utf8_filename_is_not_reported_as_replacement_character(self):
        filename = os.fsencode(self.repo) + b"/invalid-\xff.txt"
        fd = os.open(filename, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        with self.assertRaisesRegex(WorkspaceFileError, "UTF-8"):
            git_status(self.workspace_id)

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

    def test_denies_beads_quarantine_but_reads_unrelated_worktree_file(self):
        private_paths = (
            ".beads.migrated-recovery/fixture.txt",
            "nested/.BEADS.migrated-20261215T000000000000Z/fixture.txt",
        )
        for path in private_paths:
            fixture = self.repo / path
            fixture.parent.mkdir(parents=True)
            fixture.write_text("inert fixture\n", encoding="utf-8")
        # Reject the quarantine before asking Git or opening any fixture.
        with patch.object(wf, "_workspace", side_effect=AssertionError("unexpected workspace lookup")):
            for path in private_paths:
                for revision in ("head", "worktree"):
                    with self.subTest(path=path, revision=revision):
                        with self.assertRaisesRegex(WorkspaceFileError, "metadata"):
                            read_file(self.workspace_id, path, revision)

        ordinary = "docs/beads.migrated-notes/guide.txt"
        fixture = self.repo / ordinary
        fixture.parent.mkdir(parents=True)
        fixture.write_text("ordinary notes\n", encoding="utf-8")
        self.assertEqual(read_file(self.workspace_id, ordinary, "worktree")["content"], "ordinary notes\n")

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

    def test_large_untracked_directory_collapses_without_losing_tracked_changes(self):
        bulk = self.repo / "bulk"
        bulk.mkdir()
        for index in range(600):
            (bulk / (f"{index:04}-" + "x" * 115 + ".txt")).write_text("new", encoding="utf-8")
        (self.repo / "source.py").write_text("changed", encoding="utf-8")
        result = git_status(self.workspace_id)
        self.assertFalse(result["clean"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["status_detail"], "collapsed-untracked")
        states = {item["path"]: item for item in result["changed_files"]}
        self.assertTrue(states["source.py"]["unstaged"])
        self.assertTrue(states["bulk/"]["untracked"])

    def test_flat_overflow_cannot_report_clean_when_only_untracked_changes_exist(self):
        for index in range(600):
            (self.repo / (f"{index:04}-" + "x" * 115 + ".txt")).write_text("new", encoding="utf-8")
        for include_diff_stats in (False, True):
            result = git_status(self.workspace_id, include_diff_stats=include_diff_stats)
            self.assertFalse(result["clean"])
            self.assertTrue(result["truncated"])
            self.assertEqual(result["status_detail"], "tracked-only")
            self.assertEqual(result["changed_files"], [])

    def test_large_diff_stat_is_bounded_and_flagged(self):
        for index in range(300):
            (self.repo / (f"{index:04}-" + "x" * 100 + ".txt")).write_text("old", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "large tracked fixture")
        for path in self.repo.glob("*.txt"):
            path.write_text("changed", encoding="utf-8")
        result = git_status(self.workspace_id)
        self.assertFalse(result["clean"])
        self.assertTrue(result["unstaged_diff_stat_truncated"])
        self.assertFalse(result["staged_diff_stat_truncated"])
        self.assertLessEqual(len(result["unstaged_diff_stat"].encode()), 16_384)

    def test_git_listing_errors_are_not_retried(self):
        denied = WorkspaceFileError("denied")
        with patch.object(wf, "_git", side_effect=denied) as calls:
            with self.assertRaisesRegex(WorkspaceFileError, "denied"):
                wf._status_listing(self.repo)
            calls.assert_called_once()

        with patch.object(wf, "_git", side_effect=denied) as calls:
            with self.assertRaisesRegex(WorkspaceFileError, "denied"):
                wf._diff_stat(self.repo)
            calls.assert_called_once()

    def test_diff_stat_retries_output_limit_with_bounded_cached_stats(self):
        with patch.object(
            wf, "_git", side_effect=[wf._GitOutputLimit("limit"), "stats"],
        ) as calls:
            self.assertEqual(wf._diff_stat(self.repo, "--cached"), ("stats", True))

        self.assertEqual(calls.call_count, 2)
        self.assertIn("--cached", calls.call_args_list[0].args)
        self.assertIn("--cached", calls.call_args_list[1].args)
        self.assertIn("--stat-count=64", calls.call_args_list[1].args)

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
            "private.pem", ".pem", ".kube/config",
        ):
            with self.subTest(path=path), patch.object(wf, "_workspace") as resolve:
                with self.assertRaises(WorkspaceFileError):
                    read_file(self.workspace_id, path, "worktree")
                resolve.assert_not_called()

    def test_existing_protected_directories_are_denied_in_both_revisions(self):
        paths = ("credentials/token.txt", "secrets/secret.yaml", "app/SeCreTs/config.txt", "app/.AWS/config")
        for path in (*paths, "src/secrets.py"):
            file = self.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("fixture\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "path policy fixtures")
        for revision in ("head", "worktree"):
            for path in paths:
                with self.subTest(path=path, revision=revision), self.assertRaisesRegex(
                    WorkspaceFileError, "not readable",
                ):
                    read_file(self.workspace_id, path, revision)
            self.assertEqual(read_file(self.workspace_id, "src/secrets.py", revision)["content"], "fixture\n")


if __name__ == "__main__":
    unittest.main()
