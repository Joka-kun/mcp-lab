from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp_lab import developer, run_store
from mcp_lab.orchestrator import _locked_run, get_run
from mcp_lab.state import register_workspace

_PATCH = """diff --git a/value.txt b/value.txt
--- a/value.txt
+++ b/value.txt
@@ -1 +1 @@
-before
+after
"""

_TREE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class DeveloperServiceTests(unittest.TestCase):
    TASK = "mcplab-abc"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict(os.environ, {
            "MCP_LAB_STATE_DIR": str(self.root / "state"),
            "MCP_LAB_ROOT": str(self.root),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "value.txt").write_text("before\n")
        self.git("add", "value.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "base")
        (self.repo / ".beads").mkdir()
        self.workspace = register_workspace("local", self.repo).id
        self.patch_file = self.root / "candidate.patch"
        self.patch_file.write_text(_PATCH)
        installer = patch(
            "mcp_lab.artifacts.component_install_status", return_value=Path(sys.executable),
        )
        installer.start()
        self.addCleanup(installer.stop)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True, timeout=10).strip()

    def beads(self, ready_rows=None, task=None):
        """A Beads reader: ready listings plus an exact-task show response."""
        rows = ready_rows if ready_rows is not None else [
            {"id": self.TASK, "title": "Update the value", "status": "open", "priority": 1},
        ]
        show = task if task is not None else {
            "id": self.TASK, "title": "Update the value",
            "description": "Use the existing base.", "status": "open", "priority": 1,
        }

        def respond(argv, **kwargs):
            payload = rows if "ready" in argv else [show]
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload))

        return respond

    def claim(self, agent, **kwargs):
        return developer.claim_task(
            self.TASK, self.workspace, agent, "fixture",
            ["/usr/local/bin/python", "-m", "pytest"], executor="/opt/fixture", **kwargs,
        )

    def set_claim_time(self, run_id: str, value: float) -> None:
        with _locked_run(run_id) as (directory, run):
            run["claim"]["claimed_at"] = value
            from mcp_lab.orchestrator import _save

            _save(directory, run)

    def verified_run(self, agent: str = "agent-a") -> str:
        with (
            patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()),
            patch("mcp_lab.beads.is_ready", return_value=True),
            patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
                stdout="checked\n", stderr="", returncode=0,
            )),
        ):
            result = developer.submit_result(
                self.claim(agent)["run_id"], patch_path=str(self.patch_file), agent_id=agent,
            )
        self.assertEqual(result["status"], "verified", result)
        return result["run_id"]

    def test_validation_rejects_malformed_identifiers_and_checks(self):
        with patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()):
            with self.assertRaisesRegex(ValueError, "valid Beads task ID"):
                developer.claim_task(
                    "../escape", self.workspace, "agent-a", "fixture", ["/usr/bin/python"],
                )
            with self.assertRaisesRegex(ValueError, "agent_id"):
                developer.claim_task(
                    self.TASK, self.workspace, "bad agent!", "fixture", ["/usr/bin/python"],
                )
            with self.assertRaisesRegex(ValueError, "verification executable"):
                developer.claim_task(self.TASK, self.workspace, "agent-a", "fixture", [])
            with self.assertRaisesRegex(ValueError, "verification executable"):
                developer.claim_task(
                    self.TASK, self.workspace, "agent-a", "fixture", ["python\0hidden"],
                )
        with self.assertRaisesRegex(ValueError, "workflow run ID"):
            developer.submit_result("NOT-A-RUN")
        with self.assertRaisesRegex(ValueError, "workspace_id"):
            developer.run_context(self.TASK)
        with self.assertRaisesRegex(ValueError, "workflow run ID or a Beads task ID"):
            developer.run_context("!!!")

    def test_list_ready_tasks_returns_only_bounded_fields(self):
        rows = [
            {
                "id": "mcplab-a", "title": "First", "status": "open", "priority": 1,
                "assignee": "agent-a", "description": "x" * 5000, "dependencies": [1, 2],
            },
            {"id": "mcplab-b", "title": "Second", "status": "open", "priority": 2},
        ]
        with patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads(rows)):
            listed = developer.list_ready_tasks(self.workspace)
        self.assertEqual(listed, [
            {"id": "mcplab-a", "title": "First", "status": "open", "priority": 1, "assignee": "agent-a"},
            {"id": "mcplab-b", "title": "Second", "status": "open", "priority": 2},
        ])

    def test_claim_converges_on_one_run_per_task(self):
        with patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()) as native:
            first = self.claim("agent-a")
            self.assertEqual(first["status"], "claimed")
            self.assertEqual(first["run_status"], "queued")
            self.assertEqual(first["agent_id"], "agent-a")
            self.assertEqual(first["lease_seconds"], developer.CLAIM_LEASE_SECONDS)
            stored = get_run(first["run_id"])
            self.assertEqual(stored["claim"]["agent_id"], "agent-a")
            self.assertEqual(stored["beads_task"], self.TASK)
            queried = native.call_count

            second = self.claim("agent-b")
            self.assertEqual(second["status"], "claimed_by_agent")
            self.assertEqual(second["run_id"], first["run_id"])
            self.assertEqual(second["agent_id"], "agent-a")
            self.assertEqual(native.call_count, queried)

    def test_competing_agents_converge_on_exactly_one_run(self):
        agents = [f"agent-{index}" for index in range(8)]
        with patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()):
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(self.claim, agents))
        self.assertEqual(len({result["run_id"] for result in results}), 1)
        winners = [result for result in results if result["status"] in {"claimed", "reclaimed"}]
        self.assertEqual(len(winners), 1)
        for result in results:
            if result["status"] == "claimed_by_agent":
                self.assertEqual(result["agent_id"], winners[0]["agent_id"])
        stored = get_run(winners[0]["run_id"])
        self.assertEqual(stored["claim"]["agent_id"], winners[0]["agent_id"])

    def test_stale_worker_submission_is_fenced_by_attempt_identity(self):
        run_id = self.verified_run()
        run = get_run(run_id)
        stale = json.loads(json.dumps(run))
        stale["status"] = "running"
        with self.assertRaisesRegex(ValueError, "no longer current"):
            run_store.save(stale, completing=run["attempts"][-1]["id"])

    def test_same_agent_claim_refreshes_the_lease(self):
        with patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()):
            first = self.claim("agent-a")
            self.set_claim_time(first["run_id"], time.time() - 60)
            second = self.claim("agent-a")
            self.assertEqual(second["status"], "claimed")
            self.assertEqual(second["run_id"], first["run_id"])
            self.assertGreater(get_run(first["run_id"])["claim"]["claimed_at"], time.time() - 10)

    def test_expired_claim_is_reclaimed_on_the_same_run(self):
        with patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()):
            first = self.claim("agent-a")
            self.set_claim_time(
                first["run_id"], time.time() - developer.CLAIM_LEASE_SECONDS - 60,
            )
            second = self.claim("agent-b")
            self.assertEqual(second["status"], "reclaimed")
            self.assertEqual(second["run_id"], first["run_id"])
            self.assertEqual(second["agent_id"], "agent-b")
            stored = get_run(first["run_id"])
            self.assertEqual(stored["claim"]["agent_id"], "agent-b")
            history = stored["claim_history"]
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["agent_id"], "agent-a")
            self.assertGreater(history[0]["released_at"], time.time() - 60)

    def test_run_context_bounds_requests_and_reports_claim_expiry(self):
        long_request = "Update the value\n\n" + "detail. " * 1000
        with patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads(
            task={"id": self.TASK, "title": "Update the value", "description": long_request},
        )):
            run_id = self.claim("agent-a")["run_id"]

        context = developer.run_context(run_id, agent_id="agent-a")
        self.assertEqual(context["kind"], "run")
        self.assertEqual(context["run_id"], run_id)
        self.assertEqual(context["status"], "queued")
        self.assertEqual(context["task_id"], self.TASK)
        self.assertTrue(context["request_truncated"])
        self.assertEqual(len(context["request_excerpt"]), developer.MAX_CONTEXT_CHARS)
        self.assertEqual(context["attempts"], [])
        self.assertIsNotNone(context["claim"])
        self.assertFalse(context["claim"]["expired"])
        self.assertEqual(context["claim"]["agent_id"], "agent-a")

        self.set_claim_time(run_id, time.time() - developer.CLAIM_LEASE_SECONDS - 60)
        self.assertTrue(developer.run_context(run_id)["claim"]["expired"])

        with patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()):
            task_view = developer.run_context(self.TASK, workspace_id=self.workspace)
        self.assertEqual(task_view["kind"], "task")
        self.assertEqual(task_view["task"]["id"], self.TASK)

    def test_submit_result_requires_exactly_one_input(self):
        with patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()):
            run_id = self.claim("agent-a")["run_id"]
        with self.assertRaisesRegex(ValueError, "exactly one of patch_path or executor"):
            developer.submit_result(run_id)
        with self.assertRaisesRegex(ValueError, "exactly one of patch_path or executor"):
            developer.submit_result(run_id, patch_path=str(self.patch_file), executor="/opt/fixture")

    def test_submit_verifies_and_reports_bounded_results(self):
        run_id = self.verified_run()
        run = get_run(run_id)
        self.assertEqual(run["status"], "verified")
        self.assertEqual(run["claim"]["agent_id"], "agent-a")

        results = developer.run_results(run_id)
        self.assertEqual(results["status"], "verified")
        self.assertEqual(results["task_id"], self.TASK)
        self.assertEqual(len(results["attempts"]), 1)
        self.assertEqual(results["attempts"][0]["status"], "verified")
        self.assertEqual(results["check_excerpt"], "checked\n")
        self.assertTrue(_TREE.fullmatch(results["attempts"][0]["verified_tree"]))

        with self.assertRaisesRegex(ValueError, "nothing to resume"):
            developer.resume_work(run_id)

    def test_failed_runs_retry_and_succeed_after_correction(self):
        with (
            patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()),
            patch("mcp_lab.beads.is_ready", return_value=True),
            patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
                stdout="", stderr="", returncode=4,
            )),
        ):
            run_id = self.claim("agent-a")["run_id"]
            first = developer.submit_result(run_id, patch_path=str(self.patch_file))
        self.assertEqual(first["status"], "failed")
        self.assertEqual(first["attempt"]["check_exit_code"], 4)

        with (
            patch("mcp_lab.beads.is_ready", return_value=True),
            patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
                stdout="checked\n", stderr="", returncode=0,
            )),
        ):
            resumed = developer.resume_work(run_id, agent_id="agent-a")
            self.assertEqual(resumed["status"], "queued")
            second = developer.submit_result(
                run_id, patch_path=str(self.patch_file), agent_id="agent-a",
            )
        self.assertEqual(second["status"], "verified")
        self.assertEqual(len(developer.run_results(run_id)["attempts"]), 2)

    def test_queued_runs_recover_with_their_saved_inputs(self):
        with (
            patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()),
            patch("mcp_lab.beads.is_ready", return_value=True),
            patch("mcp_lab.docker_worker.launch", side_effect=[
                SimpleNamespace(stdout=_PATCH, stderr="", returncode=0),
                SimpleNamespace(stdout="checked\n", stderr="", returncode=0),
            ]),
        ):
            run_id = self.claim("agent-a")["run_id"]
            recovered = developer.resume_work(run_id, agent_id="agent-a")
        self.assertEqual(recovered["status"], "verified")
        attempts = get_run(run_id)["attempts"]
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]["input"], "executor")

    def test_queue_view_reports_depth_capacity_and_recent_runs(self):
        with patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads()):
            run_id = self.claim("agent-a")["run_id"]
        view = developer.queue_view()
        self.assertEqual(view["queued"], 1)
        self.assertEqual(view["running"], 0)
        self.assertIsInstance(view["worker_capacity"], int)
        self.assertGreaterEqual(view["worker_capacity"], 0)
        self.assertEqual([row["id"] for row in view["recent_runs"]], [run_id])

    def test_complete_work_closes_the_beads_task_once(self):
        run_id = self.verified_run()
        tree = get_run(run_id)["attempts"][-1]["verified_tree"]
        with _locked_run(run_id) as (directory, run):
            run["review"] = {"decision": "approved", "verified_tree": tree, "summary": "ok"}
            from mcp_lab.orchestrator import _save

            _save(directory, run)

        state = {"reason": None}

        def respond(argv, **kwargs):
            if "close" in argv:
                state["reason"] = argv[argv.index("--reason") + 1]
                return SimpleNamespace(returncode=0, stdout="")
            row = {"id": self.TASK, "status": "closed" if state["reason"] else "open"}
            if state["reason"]:
                row["close_reason"] = state["reason"]
            return SimpleNamespace(returncode=0, stdout=json.dumps([row]))

        with patch("mcp_lab.beads.run_bounded_process", side_effect=respond):
            result = developer.complete_work(run_id)
            self.assertEqual(result["status"], "verified")
            self.assertEqual(result["beads_outcome"], {
                "task_id": self.TASK,
                "reason": f"MCP Lab run {run_id} tree {tree}",
            })
            repeated = developer.complete_work(run_id)
            self.assertEqual(repeated["beads_outcome"], result["beads_outcome"])


if __name__ == "__main__":
    unittest.main()