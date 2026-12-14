from __future__ import annotations

import argparse
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release-reviewed.py"
SPEC = importlib.util.spec_from_file_location("release_reviewed", SCRIPT)
assert SPEC and SPEC.loader
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class ReleaseReviewedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.args = argparse.Namespace(
            run_id="1234567890abcdef" * 2, base="a" * 40, head="b" * 40,
            tree="c" * 40, repo="example/project",
        )

    def test_binds_repository_branch_and_sha_inputs(self) -> None:
        with patch.object(release, "git", return_value="https://github.com/example/project.git"):
            self.assertEqual(release.repository(Path(".")), "example/project")
        self.assertEqual(release.validate(self.args), "mcp-lab/run-1234567890ab")

    def test_rejects_malformed_sha_and_run_id(self) -> None:
        self.args.head = "not-a-sha"
        with self.assertRaisesRegex(release.ReleaseError, "expected head SHA"):
            release.validate(self.args)
        self.args.head = "b" * 40
        self.args.run_id = "../other"
        with self.assertRaisesRegex(release.ReleaseError, "run id"):
            release.validate(self.args)

    def test_bounded_runner_uses_fixed_arguments_and_hides_process_error(self) -> None:
        with patch.object(release, "run_bounded_process", side_effect=OSError("secret token")) as runner:
            with self.assertRaisesRegex(release.ReleaseError, r"command failed \(OSError\)") as raised:
                release.run(Path("."), ["git", "status"])
        runner.assert_called_once()
        self.assertNotIn("secret token", str(raised.exception))
        self.assertEqual(runner.call_args.args[0], ["git", "status"])
        self.assertNotIn("shell", runner.call_args.kwargs)

    def test_workflows_are_pinned_to_event_and_commit(self):
        row = {"status": "completed", "conclusion": "success", "head_sha": self.args.head,
               "head_branch": "main", "event": "push", "id": 13}
        good = {"workflow_runs": [row]}
        with patch.object(release, "gh", return_value=good):
            self.assertEqual(len(release.workflows(Path("."), self.args.head, "push", self.args.repo)), 2)
        for override in ({"head_sha": "f" * 40}, {"event": "pull_request"},
                         {"conclusion": "failure"}, {"head_branch": "branch"}):
            with patch.object(release, "gh", side_effect=[good, {"workflow_runs": [{**row, **override}]}]):
                self.assertFalse(release.workflows(Path("."), self.args.head, "push", self.args.repo))

    def test_merge_requires_exact_two_parents_tree_and_tip(self):
        a = self.args
        branch = release.validate(a)
        tip = "d" * 40
        repo = {"full_name": self.args.repo}
        pr = {"head": {"repo": repo, "ref": branch, "sha": a.head},
              "base": {"repo": repo, "ref": "main", "sha": a.base},
              "merged": True, "merge_commit_sha": tip}
        head = {"sha": a.head, "tree": {"sha": a.tree}, "parents": [{"sha": a.base}]}
        merged = {**head, "sha": tip, "parents": [{"sha": a.base}, {"sha": a.head}]}

        def inspect(commit, current=tip):
            with (patch.object(release, "find_pr", return_value={"number": 7}),
                  patch.object(release, "gh", side_effect=[pr, head, {"commit": {"sha": current}}, commit]),
                  patch.object(release, "workflows", return_value={"ci.yml": 8, "secrets.yml": 9})):
                return release.inspect(Path("."), a, branch)

        self.assertEqual(inspect(merged)["main"], tip)
        for bad in ({"parents": []}, {"tree": {"sha": a.base}}):
            with self.assertRaises(release.ReleaseError):
                inspect({**merged, **bad})
        with self.assertRaises(release.ReleaseError):
            inspect(merged, a.head)

    def test_sync_refuses_dirty_main_and_unrelated_remote(self):
        for answers in (["main", "dirty"], ["main", "", self.args.base, "https://github.com/other/project"]):
            with patch.object(release, "git", side_effect=answers), self.assertRaises(release.ReleaseError):
                release.sync(Path("."), self.args.base, self.args.head, self.args.repo)

    def invoke(self, *options):
        return release.main(["--run-id", self.args.run_id, "--base", self.args.base,
                             "--head", self.args.head, "--tree", self.args.tree, *options])

    def test_local_checks_are_offline_and_bind_clean_head_before_and_after(self):
        a = self.args
        with (patch.object(release, "git", side_effect=["", a.head, a.tree] * 2),
              patch.object(release, "gh", side_effect=AssertionError),
              patch.object(release, "run_bounded_process") as runner):
            runner.return_value.returncode = 0
            runner.return_value.stderr = "Ran 25 tests in 0.1s\n\nOK\n"
            runner.return_value.stdout_truncated = runner.return_value.stderr_truncated = False
            self.assertEqual(self.invoke("--ci", "local"), 0)
            self.assertIn("MCP_LAB_STATE_DIR", runner.call_args.kwargs["environment"])
            self.assertEqual(runner.call_args.args[0][1:], ["-m", "unittest", "discover", "-s", "tests"])

    def test_local_refuses_mutations_empty_suites_and_drift(self):
        a = self.args
        with patch.object(release, "git", side_effect=AssertionError):
            for flag in ("--confirm-merge", "--confirm-sync", "--confirm-deploy"):
                self.assertEqual(self.invoke("--ci", "local", flag), 1)
        for exit_code, count, after in ((1, 2, ""), (0, 0, ""), (0, 2, "dirty")):
            with (patch.object(release, "git", side_effect=["", a.head, a.tree, after, a.head, a.tree]),
                  patch.object(release, "run_bounded_process") as runner):
                runner.return_value.returncode = exit_code
                runner.return_value.stdout_truncated = runner.return_value.stderr_truncated = False
                runner.return_value.stderr = f"Ran {count} tests in 0.1s\n\nOK\n"
                self.assertEqual(self.invoke("--ci", "local"), 1)

    def test_deploy_requires_green_and_returns_only_structured_evidence(self):
        tip = "d" * 40
        for status, dirty, output, expected in [
            ("merged-awaiting-green", "", "", 1), ("merged-green", "dirty", "", 1),
            ("merged-green", "", "no backup", 1),
            ("merged-green", "", "Updated Core: old -> new\nRollback image: tag\nState backup: /snapshot\n", 0),
        ]:
            with (patch.object(release, "repository", return_value="example/project"),
                  patch.object(release, "inspect", return_value={"number": 7, "main": tip, "status": status}),
                  patch.object(release, "git", side_effect=["main", dirty, tip, self.args.tree]),
                  patch.object(release, "run", return_value=output) as runner):
                self.assertEqual(self.invoke("--confirm-deploy"), expected)
                if dirty or status != "merged-green":
                    runner.assert_not_called()
                else:
                    self.assertEqual(runner.call_args.args[1][-3:], ["--confirm", "--expected-head", tip])

    def test_rejects_non_github_or_malformed_origin(self):
        for origin in ("file:///repo", "https://github.com.evil/org/project",
                       "https://github.com/../project", "git@github.com:-x/project"):
            with patch.object(release, "git", return_value=origin), self.assertRaises(release.ReleaseError):
                release.repository(Path("."))
