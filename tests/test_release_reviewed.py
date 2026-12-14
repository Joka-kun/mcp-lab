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
            tree="c" * 40,
        )

    def test_binds_repository_branch_and_sha_inputs(self) -> None:
        self.assertEqual(release.REPOSITORY, "Joka-kun/mcp-lab")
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
            self.assertEqual(len(release.workflows(Path("."), self.args.head, "push")), 2)
        for override in ({"head_sha": "f" * 40}, {"event": "pull_request"},
                         {"conclusion": "failure"}, {"head_branch": "branch"}):
            with patch.object(release, "gh", side_effect=[good, {"workflow_runs": [{**row, **override}]}]):
                self.assertFalse(release.workflows(Path("."), self.args.head, "push"))

    def test_merge_requires_exact_two_parents_tree_and_tip(self):
        a = self.args
        branch = release.validate(a)
        tip = "d" * 40
        repo = {"full_name": release.REPOSITORY}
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
                release.sync(Path("."), self.args.base, self.args.head)
