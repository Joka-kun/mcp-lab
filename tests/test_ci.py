from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mcp_lab.ci import inspect_run_ci
from mcp_lab.cli import main


class WorkflowCITests(unittest.TestCase):
    def setUp(self):
        self.commit = "a" * 40
        self.other = "b" * 40
        self.head = {"head": {"sha": self.commit}}
        self.run = {"delivery": {
            "repository": "example/project", "commit": self.commit,
            "pull_request": "https://github.com/Example/Project/pull/42",
        }}
        temporary = self.enterContext(TemporaryDirectory())
        self.enterContext(patch("mcp_lab.ci.private_state_dir", return_value=Path(temporary)))
        self.enterContext(patch("mcp_lab.ci.get_run", return_value=self.run))
        self.enterContext(patch("mcp_lab.ci.shutil.which", return_value="/usr/bin/gh"))
        self.github = self.enterContext(patch("mcp_lab.ci._github"))

    def check(self, conclusion="success", *, sha=None, status="completed"):
        return {
            "head_sha": sha or self.commit, "name": "tests",
            "status": status, "conclusion": conclusion,
        }

    def responses(self, *rows, final=None, total=None):
        self.github.side_effect = [
            self.head, {"check_runs": list(rows), "total_count": len(rows) if total is None else total},
            final or self.head,
        ]

    def test_exact_head_via_cli_uses_only_read_requests(self):
        self.responses(self.check(), self.check("failure", sha=self.other))
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["workflow", "ci", "test-run", "--require-check", "tests"]), 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "success")
        calls = [call.args[3:] for call in self.github.call_args_list]
        self.assertEqual(calls[0], ("--method", "GET", "repos/example/project/pulls/42"))
        self.assertEqual(calls[2], calls[0])
        self.assertEqual(calls[1][:3], (
            "--method", "GET", f"repos/example/project/commits/{self.commit}/check-runs",
        ))

    def test_head_changed_before_or_during_inspection(self):
        new_head = {"head": {"sha": self.other}}
        self.github.side_effect = [new_head]
        first = inspect_run_ci("test-run", ["tests"])
        self.assertEqual(self.github.call_count, 1)
        self.responses(self.check(), final=new_head)
        self.assertEqual(first, inspect_run_ci("test-run", ["tests"]))
        self.assertEqual(first["status"], "head_changed")

    def test_missing_pending_incomplete_and_failed_checks_do_not_pass(self):
        cases = [
            ("missing", [self.check(sha=self.other)], 1),
            ("pending", [self.check(None, status="in_progress")], 1),
            ("incomplete", [self.check()], 101),
            ("failure", [self.check(), self.check("failure")], 2),
        ]
        for expected, rows, total in cases:
            with self.subTest(expected=expected):
                self.responses(*rows, total=total)
                self.assertEqual(inspect_run_ci("test-run", ["tests"])["status"], expected)

    def test_required_names_preserve_order_and_reject_malformed_evidence(self):
        invalid = dict(self.check(), name=["tests"])
        self.responses(invalid, self.check())
        result = inspect_run_ci("test-run", ["second", "tests", "first", "second"])
        self.assertEqual(result["status"], "missing")
        self.assertEqual(result["missing_checks"], ["second", "first"])
        self.responses(dict(self.check(), status={"value": "completed"}))
        self.assertEqual(inspect_run_ci("test-run", ["tests"])["status"], "pending")
        self.responses(dict(self.check(), conclusion=["success"]))
        self.assertEqual(inspect_run_ci("test-run", ["tests"])["status"], "failure")

    def test_multiple_required_checks_keep_order_and_duplicate_failure(self):
        self.responses(
            self.check(),
            dict(self.check(), name="lint"),
            dict(self.check("failure"), name="lint"),
            dict(self.check("failure"), name=["tests"]),
            dict(self.check("failure"), name={"name": "lint"}),
        )
        result = inspect_run_ci("test-run", ["build", "lint", "tests", "build", "scan"])
        self.assertEqual(result["status"], "failure")
        self.assertEqual(result["missing_checks"], ["build", "scan"])
        self.assertEqual(result["required_checks"], ["build", "lint", "tests", "scan"])
        self.assertEqual(len(result["checks"]), 5)

    def test_unconfigured_required_checks_only_show_observations(self):
        self.responses(self.check())
        self.assertEqual(inspect_run_ci("test-run", [])["status"], "observed")

    def test_object_receipt_extracts_the_same_pull_request_number(self):
        self.run["delivery"]["pull_request"] = {
            "url": "https://github.com/Example/Project/pull/42", "number": 42, "draft": True,
        }
        self.responses(self.check())
        result = inspect_run_ci("test-run", ["tests"])
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["pull_request"], "https://github.com/Example/Project/pull/42")
        calls = [call.args[3:] for call in self.github.call_args_list]
        self.assertEqual(calls[0], ("--method", "GET", "repos/example/project/pulls/42"))


if __name__ == "__main__":
    unittest.main()
