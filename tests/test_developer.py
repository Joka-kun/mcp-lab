from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp_lab import developer, run_store
from mcp_lab.orchestrator import _locked_run, get_run
from mcp_lab.state import register_workspace

PATCH = """diff --git a/value.txt b/value.txt
--- a/value.txt
+++ b/value.txt
@@ -1 +1 @@
-before
+after
"""

_TREE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}\Z")


class FakeBeads:
    """A fake `bd` store modelling the qualified native ownership semantics.

    Claim is atomic and owner-exclusive; the owner may re-claim its live
    task; a non-owner claim fails while the lease is live and succeeds
    after a scoped reclaim released an expired lease; only the owner's
    heartbeat succeeds; a guarded update (the CAS close) writes only while
    its --if-assignee/--if-status preconditions hold and exits 13
    otherwise.
    """

    TASK = "mcplab-abc"

    def __init__(self, owner: str | None = None):
        self.owner = owner
        self.lease_expired = False
        self.closed_reason: str | None = None
        self.calls: list[list[str]] = []
        self._lock = threading.Lock()

    def _actor(self, argv: list[str]) -> str:
        return argv[argv.index("--actor") + 1]

    def __call__(self, argv, **kwargs):
        with self._lock:
            self.calls.append(list(argv))
            return self._dispatch(argv)

    def _dispatch(self, argv):
        if "ready" in argv:
            rows = [{
                "id": self.TASK, "title": "Update the value",
                "status": "open" if self.owner is None else "in_progress",
                "priority": 1,
            }]
            return SimpleNamespace(returncode=0, stdout=json.dumps(rows))
        if "show" in argv:
            task = {
                "id": self.TASK, "title": "Update the value",
                "description": "Use the existing base.",
                "status": "closed" if self.closed_reason else (
                    "in_progress" if self.owner else "open"
                ),
                "priority": 1,
            }
            if self.owner and not self.closed_reason:
                task["assignee"] = self.owner
            if self.closed_reason:
                task["close_reason"] = self.closed_reason
            return SimpleNamespace(returncode=0, stdout=json.dumps([task]))
        if "reclaim" in argv:
            if self.owner and self.lease_expired:
                released = self.owner
                self.owner = None
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    "count": 1, "reclaimed": [{"id": self.TASK, "assignee": released}],
                }))
            return SimpleNamespace(returncode=0, stdout=json.dumps({"count": 0, "reclaimed": []}))
        if "heartbeat" in argv:
            actor = self._actor(argv)
            if self.owner == actor and not self.closed_reason:
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    "id": self.TASK, "status": "in_progress", "assignee": actor,
                }))
            return SimpleNamespace(returncode=1, stdout="", stderr="not the owner")
        if "close" in argv:
            self.closed_reason = argv[argv.index("--reason") + 1]
            return SimpleNamespace(returncode=0, stdout="")
        if "update" in argv and "--claim" in argv:
            actor = self._actor(argv)
            if self.owner in (None, actor) and not self.closed_reason:
                self.owner = actor
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    "id": self.TASK, "status": "in_progress", "assignee": actor,
                }))
            return SimpleNamespace(returncode=1, stdout="", stderr="already owned")
        if "update" in argv and "--if-assignee" in argv:
            # The guarded CAS update: it writes only while the preconditions
            # hold and exits 13 otherwise, exactly like the native contract.
            actor = self._actor(argv)
            if_assignee = argv[argv.index("--if-assignee") + 1]
            if_status = argv[argv.index("--if-status") + 1]
            notes = argv[argv.index("--notes") + 1]
            current = (
                "closed" if self.closed_reason
                else "in_progress" if self.owner else "open"
            )
            if self.owner == if_assignee and current == if_status:
                self.closed_reason = notes
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    "id": self.TASK, "status": "closed", "assignee": actor,
                }))
            return SimpleNamespace(returncode=13, stdout="", stderr="precondition failed")
        raise AssertionError(f"unexpected bd argv: {argv}")

    def commands(self, *words: str) -> list[list[str]]:
        return [call for call in self.calls if all(word in call for word in words)]


class DeveloperServiceTests(unittest.TestCase):
    TASK = FakeBeads.TASK

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict(os.environ, {
            "MCP_LAB_STATE_DIR": str(self.root / "state"),
            "MCP_LAB_ROOT": str(self.root),
            # These tests exercise the explicitly selected local development
            # mode (mocked Docker backend); hardened broker execution has its
            # own regression coverage in tests/test_execution_mode.py.
            "MCP_LAB_EXECUTION_MODE": "direct",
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
        self.patch_file.write_text(PATCH)
        self.installer = patch(
            "mcp_lab.artifacts.component_install_status", return_value=Path(sys.executable),
        )
        self.installer.start()
        self.addCleanup(self.installer.stop)
        self.beads = FakeBeads()
        self.reader = patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads)
        self.reader.start()
        self.addCleanup(self.reader.stop)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True, timeout=10).strip()

    def claim(self, principal: str = "mcplab-session-a", **kwargs):
        return developer.claim_task(
            self.TASK, self.workspace, principal, "fixture",
            ["/usr/local/bin/python", "-m", "pytest"],
            executor="/opt/fixture", **kwargs,
        )

    def verified_run(self, principal: str = "mcplab-session-a") -> dict:
        first = self.claim(principal)
        with patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
            stdout="checked\n", stderr="", returncode=0,
        )):
            result = developer.submit_result(
                first["run_id"], patch_path=str(self.patch_file),
                principal=principal, attempt_id=first["attempt_id"],
            )
        self.assertEqual(result["status"], "verified", result)
        return {"run_id": result["run_id"], "attempt_id": first["attempt_id"]}

    def test_claim_infers_unique_project_and_passes_profile_memory(self):
        project = SimpleNamespace(id="project-1", workspace_id=self.workspace)
        with patch("mcp_lab.projects.list_projects", return_value=[project]):
            first = developer.claim_task(
                self.TASK, self.workspace, "mcplab-session-a", "fixture",
                ["/usr/local/bin/python"], executor="/opt/fixture", memory_bytes=2048,
            )
        stored = get_run(first["run_id"])
        self.assertEqual(stored["project_id"], "project-1")
        self.assertEqual(stored["resource_memory_bytes"], 2048)
        context = developer.run_context(first["run_id"])
        self.assertEqual(context["project_id"], "project-1")
        self.assertEqual(context["status"], "queued")
        self.assertEqual(context["handoff"], {
            "tool": "dev_results", "run_id": first["run_id"],
            "task_id": self.TASK, "workspace_id": self.workspace,
            "project_id": "project-1", "base_commit": stored["base_commit"],
            "spec_change": None,
        })

    def test_project_mismatch_and_ambiguity_fail_before_beads_claim(self):
        other = SimpleNamespace(id="other-project", workspace_id="another-workspace")
        with patch("mcp_lab.projects.get_project", return_value=other):
            with self.assertRaisesRegex(ValueError, "different workspace"):
                self.claim(project_id="other-project")
        self.assertFalse(self.beads.commands("--claim"))
        projects = [
            SimpleNamespace(id="project-a", workspace_id=self.workspace),
            SimpleNamespace(id="project-b", workspace_id=self.workspace),
        ]
        with patch("mcp_lab.projects.list_projects", return_value=projects):
            with self.assertRaisesRegex(ValueError, "multiple registered projects"):
                self.claim()
        self.assertFalse(self.beads.commands("--claim"))

    def test_reclaim_preserves_submission_project_and_memory(self):
        project = SimpleNamespace(id="project-1", workspace_id=self.workspace)
        with patch("mcp_lab.projects.list_projects", return_value=[project]):
            first = self.claim(memory_bytes=4096)
        self.beads.lease_expired = True
        with patch("mcp_lab.projects.list_projects", return_value=[]):
            second = self.claim("mcplab-session-b", memory_bytes=8192)
        self.assertEqual(second["status"], "reclaimed")
        stored = get_run(first["run_id"])
        self.assertEqual(stored["project_id"], "project-1")
        self.assertEqual(stored["resource_memory_bytes"], 4096)

    def test_reclaim_reuses_original_spec_change_when_omitted(self):
        first = self.claim(spec_change="original-change")
        self.beads.lease_expired = True
        second = self.claim("mcplab-session-b")
        self.assertEqual(second["status"], "reclaimed")
        self.assertEqual(second["run_id"], first["run_id"])
        self.assertEqual(get_run(first["run_id"])["spec_change"], "original-change")

    def test_conflicting_spec_change_is_rejected_before_native_claim(self):
        first = self.claim(spec_change="original-change")
        self.beads.lease_expired = True
        before = len(self.beads.commands("--claim"))
        with self.assertRaisesRegex(ValueError, "OpenSpec change conflicts"):
            self.claim("mcplab-session-b", spec_change="different-change")
        self.assertEqual(len(self.beads.commands("--claim")), before)
        self.assertEqual(self.beads.owner, "mcplab-session-a")
        self.assertEqual(get_run(first["run_id"])["beads_attempt"], first["attempt_id"])

    def test_independent_review_has_operator_owned_memory_budget(self):
        with (
            patch.dict(os.environ, {"MCP_LAB_REVIEWER": "/opt/reviewer",
                                    "MCP_LAB_REVIEW_MEMORY_BYTES": "3221225472"}),
            patch("mcp_lab.developer.get_run", return_value={}),
            patch("mcp_lab.developer._require_attempt", return_value="token"),
            patch("mcp_lab.orchestrator.review_run", return_value={
                "status": "verified", "review": {"decision": "approved"},
            }) as review,
        ):
            result = developer.review_work("a" * 32, "token")
            self.assertEqual(result["decision"], "approved")
            review.assert_called_once_with("a" * 32, "/opt/reviewer",
                                           require_beads_attempt="token", memory_bytes=3221225472)

    def test_fractional_cpu_profile_and_reclaim(self):
        profile = {"worker_image": "mcp-lab:test-worker",
                   "check": ["/usr/local/bin/python"], "cpus": 0.25}
        with patch.dict(os.environ, {"MCP_LAB_TEST_PROFILES_JSON": json.dumps({"unit": profile})}):
            self.assertEqual(developer.resolve_test_profile("unit")["cpus"], 0.25)
        first = self.claim(cpus=0.25)
        self.beads.lease_expired = True
        second = self.claim("mcplab-session-b", cpus=1)
        self.assertEqual(second["status"], "reclaimed")
        self.assertEqual(get_run(first["run_id"])["resource_cpus"], 0.25)

    def test_operator_test_profile_rejects_invalid_cpus(self):
        for value in (None, True, 0, -1, "0.25", float("inf"), float("nan")):
            profile = {"worker_image": "mcp-lab:test-worker",
                       "check": ["/usr/local/bin/python"], "cpus": value}
            with self.subTest(value=value), patch.dict(
                os.environ, {"MCP_LAB_TEST_PROFILES_JSON": json.dumps({"unit": profile})},
            ):
                with self.assertRaisesRegex(ValueError, "cpus must be a positive finite number"):
                    developer.resolve_test_profile("unit")

    def test_operator_test_profile_rejects_invalid_memory(self):
        for value in (None, True, 0, -1, 1.5, "1024"):
            profile = {
                "worker_image": "mcp-lab:test-worker",
                "check": ["/usr/local/bin/python"],
                "memory_bytes": value,
            }
            with self.subTest(value=value), patch.dict(
                os.environ, {"MCP_LAB_TEST_PROFILES_JSON": json.dumps({"unit": profile})},
            ):
                with self.assertRaisesRegex(ValueError, "memory_bytes must be a positive integer"):
                    developer.resolve_test_profile("unit")

    def test_claim_records_native_ownership_on_the_run(self):
        first = self.claim(agent_id="helper-label")
        self.assertEqual(first["status"], "claimed")
        self.assertEqual(first["run_status"], "queued")
        self.assertEqual(first["agent_id"], "mcplab-session-a")
        self.assertRegex(first["attempt_id"], r"[0-9a-f]{32}")
        stored = get_run(first["run_id"])
        self.assertEqual(stored["beads_principal"], "mcplab-session-a")
        self.assertEqual(stored["beads_attempt"], first["attempt_id"])
        self.assertEqual(stored["beads_label"], "helper-label")
        self.assertEqual(stored["beads_task"], self.TASK)
        self.assertNotIn("claim", stored)
        self.assertNotIn("claim_history", stored)

    def test_competing_principals_converge_on_one_run(self):
        first = self.claim("mcplab-session-a")
        second = self.claim("mcplab-session-b")
        self.assertEqual(second["status"], "claimed_by_agent")
        self.assertEqual(second["run_id"], first["run_id"])
        self.assertEqual(second["agent_id"], "mcplab-session-a")
        counts: dict[str, int] = {}
        with run_store._database() as database:
            for status, total in database.execute(
                "SELECT status, COUNT(*) FROM workflow_runs GROUP BY status"
            ):
                counts[status] = total
        self.assertEqual(counts.get("queued"), 1)

    def test_concurrent_claims_converge_on_exactly_one_run(self):
        from concurrent.futures import ThreadPoolExecutor

        principals = [f"mcplab-session-{index}" for index in range(100)]
        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(self.claim, principals))
        winners = [result for result in results if result["status"] in {"claimed", "reclaimed"}]
        self.assertEqual(len(winners), 1)
        # Losers neither create nor mutate the execution record: they only
        # learn about the recorded run and the current owner.
        for result in results:
            if result["status"] == "claimed_by_agent":
                self.assertEqual(result["agent_id"], winners[0]["agent_id"])
                self.assertIsNone(result["attempt_id"])
                if result["run_id"] is not None:
                    self.assertEqual(result["run_id"], winners[0]["run_id"])
        ids = {result["run_id"] for result in results if result["run_id"] is not None}
        self.assertEqual(ids, {winners[0]["run_id"]})
        counts: dict[str, int] = {}
        with run_store._database() as database:
            for status, total in database.execute(
                "SELECT status, COUNT(*) FROM workflow_runs GROUP BY status"
            ):
                counts[status] = total
        # Exactly one run exists: the losers never started one.
        self.assertEqual(sum(counts.values()), 1)
        stored = get_run(winners[0]["run_id"])
        self.assertEqual(stored["beads_principal"], winners[0]["agent_id"])
        self.assertRegex(stored["beads_attempt"], r"[0-9a-f]{32}")

    def test_expired_ownership_is_reclaimed_on_the_same_run(self):
        first = self.claim("mcplab-session-a")
        self.beads.lease_expired = True
        second = self.claim("mcplab-session-b")
        self.assertEqual(second["status"], "reclaimed")
        self.assertEqual(second["run_id"], first["run_id"])
        self.assertEqual(second["agent_id"], "mcplab-session-b")
        stored = get_run(first["run_id"])
        self.assertEqual(stored["beads_principal"], "mcplab-session-b")
        self.assertNotEqual(stored["beads_attempt"], first["attempt_id"])
        self.assertEqual(self.beads.owner, "mcplab-session-b")

    def test_transferred_ownership_does_not_inherit_the_previous_agent_label(self):
        first = self.claim("mcplab-session-a", agent_id="old-agent")
        self.beads.lease_expired = True
        second = self.claim("mcplab-session-b")
        self.assertEqual(second["status"], "reclaimed")
        self.assertEqual(second["run_id"], first["run_id"])
        self.assertNotIn("beads_label", get_run(second["run_id"]))

    def test_same_principal_preserves_its_agent_label_on_retry(self):
        first = self.claim("mcplab-session-a", agent_id="agent-a")
        second = self.claim("mcplab-session-a")
        self.assertEqual(second["run_id"], first["run_id"])
        self.assertEqual(get_run(second["run_id"])["beads_label"], "agent-a")

    def test_multiplexed_channel_cannot_rotate_live_attempt(self):
        first = self.claim(allow_same_owner=False, agent_id="first")
        again = self.claim(allow_same_owner=False, agent_id="second")
        self.assertEqual(again["status"], "claimed_by_agent")
        self.assertIsNone(again["attempt_id"])
        stored = get_run(first["run_id"])
        self.assertEqual(stored["beads_attempt"], first["attempt_id"])
        self.assertEqual(stored["beads_label"], "first")

    def test_multiplexed_channel_can_recover_expired_lease(self):
        first = self.claim(allow_same_owner=False)
        self.beads.lease_expired = True
        again = self.claim(allow_same_owner=False)
        self.assertEqual(again["status"], "reclaimed")
        self.assertEqual(again["run_id"], first["run_id"])
        self.assertNotEqual(again["attempt_id"], first["attempt_id"])

    def test_multiplexed_channel_concurrent_claims_return_one_token(self):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: self.claim(
                allow_same_owner=False, agent_id=f"client-{i}"), range(8)))
        winners = [result for result in results if result["attempt_id"]]
        self.assertEqual(len(winners), 1)
        self.assertEqual(get_run(winners[0]["run_id"])["beads_attempt"], winners[0]["attempt_id"])

    def test_the_same_principal_reclaiming_mints_a_new_attempt(self):
        first = self.claim("mcplab-session-a")
        again = self.claim("mcplab-session-a")
        self.assertEqual(again["status"], "claimed")
        self.assertEqual(again["run_id"], first["run_id"])
        self.assertNotEqual(again["attempt_id"], first["attempt_id"])
        self.assertEqual(get_run(first["run_id"])["beads_attempt"], again["attempt_id"])

    def test_stale_attempt_tokens_are_rejected(self):
        run_id = self.claim("mcplab-session-a")["run_id"]
        fresh = self.claim("mcplab-session-a")
        self.assertEqual(get_run(run_id)["beads_attempt"], fresh["attempt_id"])
        with self.assertRaisesRegex(ValueError, "no longer current"):
            developer.submit_result(
                run_id, patch_path=str(self.patch_file),
                principal="mcplab-session-a", attempt_id="0" * 32,
            )

    def test_crash_between_claim_and_run_recovers_by_reclaim(self):
        real_start = developer.start_run
        calls = {"n": 0}

        def flaky_start(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("crash after the claim")
            return real_start(*args, **kwargs)

        with patch("mcp_lab.developer.start_run", side_effect=flaky_start):
            with self.assertRaises(OSError):
                self.claim("mcplab-session-a")
        # The task stays owned in Beads with no run record; after the native
        # lease expires, the next claim reclaims it and the idempotent
        # submission creates the missing run.
        self.assertEqual(self.beads.owner, "mcplab-session-a")
        with run_store._database() as database:
            total = database.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0]
        self.assertEqual(total, 0)
        self.beads.lease_expired = True
        second = self.claim("mcplab-session-b")
        self.assertEqual(second["status"], "reclaimed")
        self.assertEqual(second["agent_id"], "mcplab-session-b")
        self.assertEqual(get_run(second["run_id"])["beads_principal"], "mcplab-session-b")

    def test_heartbeat_work_renews_the_native_lease(self):
        first = self.claim("mcplab-session-a")
        run_id, token = first["run_id"], first["attempt_id"]
        # run_context is a pure read: it never refreshes the lease.
        context = developer.run_context(run_id, principal="mcplab-session-a")
        self.assertEqual(context["ownership"]["agent_id"], "mcplab-session-a")
        self.assertTrue(context["ownership"]["current"])
        self.assertFalse(self.beads.commands("heartbeat"))

        renewed = developer.heartbeat_work(
            run_id, principal="mcplab-session-a", attempt_id=token,
        )
        self.assertTrue(renewed["ownership_current"])
        self.assertEqual(renewed["attempt_id"], token)
        self.assertTrue(self.beads.commands("--actor", "mcplab-session-a", "heartbeat"))

        # A missing or superseded token is refused, never bypassed.
        with self.assertRaisesRegex(ValueError, "required"):
            developer.heartbeat_work(run_id, principal="mcplab-session-a")
        with self.assertRaisesRegex(ValueError, "no longer current"):
            developer.heartbeat_work(run_id, principal="mcplab-session-a", attempt_id="0" * 32)
        # A foreign principal cannot renew another session's ownership.
        with self.assertRaisesRegex(ValueError, "belongs to another session"):
            developer.heartbeat_work(
                run_id, principal="mcplab-session-b", attempt_id=token,
            )
        # A transferred ownership is reported, not silently renewed.
        self.beads.owner = "mcplab-session-x"
        with self.assertRaisesRegex(ValueError, "ownership was transferred"):
            developer.heartbeat_work(
                run_id, principal="mcplab-session-a", attempt_id=token,
            )

    def test_transferred_ownership_blocks_submit_and_reports(self):
        first = self.claim("mcplab-session-a")
        run_id, token = first["run_id"], first["attempt_id"]
        self.beads.owner = "mcplab-session-x"
        with self.assertRaisesRegex(ValueError, "ownership was transferred"):
            developer.submit_result(
                run_id, patch_path=str(self.patch_file),
                principal="mcplab-session-a", attempt_id=token,
            )
        with self.assertRaisesRegex(ValueError, "belongs to another session"):
            developer.resume_work(
                run_id, principal="mcplab-session-b", attempt_id=token,
            )

    def test_run_context_recommends_only_the_recorded_next_step(self):
        run_id = "a" * 32
        owner, other = "mcplab-session-a", "mcplab-session-b"
        tree = "c" * 64
        verified = {"status": "verified", "attempts": [{"verified_tree": tree}]}
        approved = {**verified, "review": {"decision": "approved", "verified_tree": tree}}
        published = {**approved, "delivery": {"tree": tree, "pull_request": {"number": 1}}}
        completed = {**published, "beads_outcome": {"task_id": self.TASK}}
        cases = [
            ({"status": "awaiting_candidate"}, "dev_submit_patch", "dev_claim"),
            ({"status": "queued"}, "dev_results", "dev_results"),
            ({"status": "running"}, "dev_results", "dev_results"),
            ({"status": "failed"}, "dev_resume", "dev_claim"),
            ({"status": "interrupted"}, "dev_resume", "dev_claim"),
            ({"status": "unknown"}, "dev_results", "dev_results"),
            ({"status": "verified", "review": {"decision": "approved"}}, "dev_results", "dev_results"),
            (verified, "dev_review", "dev_claim"),
            ({**approved, "attempts": [{"verified_tree": "e" * 64}]}, "dev_review", "dev_claim"),
            (approved, "dev_publish_preview", "dev_publish_preview"),
            (published, "dev_complete", "dev_claim"),
            ({**approved, "delivery": {"tree": "f" * 64, "pull_request": {"number": 2}}},
             "dev_results", "dev_results"),
            ({**approved, "local_publication": {"status": "published", "tree_sha": tree}}, "dev_complete", "dev_claim"),
            (completed, "dev_results", "dev_results"),
        ]
        for fields, current, foreign in cases:
            for principal, expected in ((owner, current), (other, foreign)):
                run = {**fields, "beads_task": self.TASK, "workspace_id": self.workspace,
                       "beads_principal": owner, "beads_attempt": "not-public"}
                with self.subTest(state=fields, caller=principal), patch(
                    "mcp_lab.developer.get_run", return_value=run,
                ):
                    context = developer.run_context(run_id, principal=principal)
                    self.assertEqual(context["handoff"]["tool"], expected)
                    self.assertEqual(context["handoff"]["run_id"], run_id)
                    self.assertNotIn("not-public", repr(context))

    def test_submit_verifies_and_reports_bounded_results(self):
        verified = self.verified_run()
        run_id, token = verified["run_id"], verified["attempt_id"]
        run = get_run(run_id)
        self.assertEqual(run["status"], "verified")
        results = developer.run_results(run_id, principal="mcplab-session-a")
        self.assertEqual(results["status"], "verified")
        self.assertEqual(results["task_id"], self.TASK)
        self.assertEqual(len(results["attempts"]), 1)
        self.assertEqual(results["attempts"][0]["status"], "verified")
        self.assertEqual(results["check_excerpt"], "checked\n")
        self.assertTrue(_TREE.fullmatch(results["attempts"][0]["verified_tree"]))
        self.assertTrue(results["ownership"]["current"])
        # Pure reads neither renew the lease nor disclose the token.
        beats = len(self.beads.commands("heartbeat"))
        developer.run_results(run_id, principal="mcplab-session-a")
        developer.run_context(run_id, principal="mcplab-session-a")
        self.assertEqual(len(self.beads.commands("heartbeat")), beats)
        self.assertNotIn("beads_attempt", results)

        with self.assertRaisesRegex(ValueError, "nothing to resume"):
            developer.resume_work(run_id, principal="mcplab-session-a", attempt_id=token)

    def test_confirmed_local_publication_records_attempt_bound_receipt(self):
        principal = developer.server_principal()
        verified = self.verified_run(principal)
        run_id, attempt_id = verified["run_id"], verified["attempt_id"]
        attempt_record_id = get_run(run_id)["attempts"][-1]["id"]

        with self.assertRaisesRegex(ValueError, "explicit user confirmation"):
            developer.publish_local(run_id, attempt_id, confirmed=False)

        from mcp_lab.orchestrator import _locked_run, _save

        with _locked_run(run_id) as (directory, run):
            tree = run["attempts"][-1]["verified_tree"]
            run["review"] = {
                "decision": "approved",
                "verified_tree": tree,
                "summary": "independent review approved the exact tree",
            }
            base_commit = run["base_commit"]
            _save(directory, run)

        requests = []

        class FakeBrokerClient:
            def __init__(self, socket_path, *, timeout=None):
                self.socket_path = socket_path
                self.timeout = timeout

            def call(self, request):
                requests.append(request)
                return {
                    "status": "created",
                    "workspace_id": request["workspace_id"],
                    "attempt_id": request["attempt_id"],
                    "branch": f"mcp-lab/run-{request['run_id']}-attempt-{request['attempt_id']}",
                    "commit_sha": "a" * 40,
                    "base_commit": request["base_commit"],
                    "tree_sha": request["verified_tree"],
                    "worktree_modified": False,
                    "index_modified": False,
                    "conflicts_checked": True,
                }

        with (
            patch("mcp_lab.broker.broker_socket_from_environment", return_value=self.root / "broker.sock"),
            patch("mcp_lab.broker.BrokerClient", FakeBrokerClient),
        ):
            result = developer.publish_local(run_id, attempt_id, confirmed=True)

        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["operation"], "workspace.git.publish")
        self.assertEqual(requests[0]["run_id"], run_id)
        self.assertEqual(requests[0]["attempt_id"], attempt_record_id)
        self.assertEqual(requests[0]["base_commit"], base_commit)
        self.assertEqual(requests[0]["verified_tree"], tree)
        self.assertIs(requests[0]["confirmed"], True)
        self.assertEqual(result["local_publication"]["branch"], f"mcp-lab/run-{run_id}-attempt-{attempt_record_id}")
        self.assertEqual(result["local_publication"]["tree_sha"], tree)
        stored = get_run(run_id)
        self.assertEqual(stored["local_publication"]["attempt_id"], attempt_record_id)
        self.assertEqual(stored["local_publication"]["commit_sha"], "a" * 40)

    def test_failed_runs_retry_and_succeed_after_correction(self):
        first_claim = self.claim()
        run_id, token = first_claim["run_id"], first_claim["attempt_id"]
        with patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
            stdout="", stderr="", returncode=4,
        )):
            first = developer.submit_result(
                run_id, patch_path=str(self.patch_file),
                principal="mcplab-session-a", attempt_id=token,
            )
        self.assertEqual(first["status"], "failed")
        self.assertEqual(first["attempt"]["check_exit_code"], 4)

        with patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
            stdout="checked\n", stderr="", returncode=0,
        )):
            resumed = developer.resume_work(
                run_id, principal="mcplab-session-a", attempt_id=token,
            )
            self.assertEqual(resumed["status"], "queued")
            second = developer.submit_result(
                run_id, patch_path=str(self.patch_file),
                principal="mcplab-session-a", attempt_id=token,
            )
        self.assertEqual(second["status"], "verified")
        self.assertEqual(len(developer.run_results(run_id)["attempts"]), 2)

    def test_claim_without_inputs_awaits_an_external_candidate(self):
        first = developer.claim_task(
            self.TASK, self.workspace, "mcplab-session-a", "fixture",
            ["/usr/local/bin/python", "-m", "pytest"],
        )
        self.assertEqual(first["status"], "claimed")
        self.assertEqual(first["run_status"], "awaiting_candidate")
        self.assertRegex(first["attempt_id"], r"[0-9a-f]{32}")
        stored = get_run(first["run_id"])
        self.assertEqual(stored["status"], "awaiting_candidate")
        self.assertEqual(stored["beads_principal"], "mcplab-session-a")
        self.assertEqual(stored["beads_task"], self.TASK)

    def test_complete_work_requires_the_current_owner(self):
        verified = self.verified_run()
        run_id, token = verified["run_id"], verified["attempt_id"]
        verified_record = get_run(run_id)
        attempt_record_id = verified_record["attempts"][-1]["id"]
        tree = verified_record["attempts"][-1]["verified_tree"]
        base_commit = verified_record["base_commit"]
        local_branch = f"mcp-lab/run-{run_id}-attempt-{attempt_record_id}"
        local_commit = "a" * 40
        local_receipt = {
            "workspace_id": verified_record["workspace_id"],
            "attempt_id": attempt_record_id,
            "branch": local_branch,
            "commit_sha": local_commit,
            "base_commit": base_commit,
            "tree_sha": tree,
        }
        with _locked_run(run_id) as (directory, run):
            run["review"] = {"decision": "approved", "verified_tree": tree, "summary": "ok"}
            run["local_publication"] = {
                "status": "published",
                "workspace_id": run["workspace_id"],
                **local_receipt,
                "worktree_modified": False,
                "index_modified": False,
                "conflicts_checked": True,
            }
            from mcp_lab.orchestrator import _save

            _save(directory, run)
        # A receipt from another workspace must never close this workspace's task.
        with _locked_run(run_id) as (directory, run):
            run["local_publication"]["workspace_id"] = "other-workspace"
            _save(directory, run)
        with self.assertRaisesRegex(ValueError, "local publication receipt"):
            developer.complete_work(run_id, principal="mcplab-session-a", attempt_id=token)
        self.assertFalse(self.beads.closed_reason)
        with _locked_run(run_id) as (directory, run):
            run["local_publication"]["workspace_id"] = verified_record["workspace_id"]
            _save(directory, run)
        # A missing or superseded token is refused, never bypassed.
        with self.assertRaisesRegex(ValueError, "required"):
            developer.complete_work(run_id, principal="mcplab-session-a")
        with self.assertRaisesRegex(ValueError, "no longer current"):
            developer.complete_work(run_id, principal="mcplab-session-a", attempt_id="0" * 32)
        # The native close is a CAS update: a transferred owner fails the
        # precondition and the task is left untouched for the new owner.
        self.beads.owner = "mcplab-session-x"
        with self.assertRaisesRegex(ValueError, "ownership was transferred"):
            developer.complete_work(run_id, principal="mcplab-session-a", attempt_id=token)
        self.assertFalse(self.beads.closed_reason)
        # The live owner closes the task with the verified run receipt.
        self.beads.owner = "mcplab-session-a"
        result = developer.complete_work(run_id, principal="mcplab-session-a", attempt_id=token)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["beads_outcome"], {
            "task_id": self.TASK,
            "reason": f"MCP Lab run {run_id} base {base_commit} tree {tree} local branch {local_branch} commit {local_commit}",
            "base_commit": base_commit,
            "verified_tree": tree,
            "local_publication": local_receipt,
        })
        repeated = developer.complete_work(run_id, principal="mcplab-session-a", attempt_id=token)
        self.assertEqual(repeated["beads_outcome"], result["beads_outcome"])

    def test_queue_view_reports_depth_capacity_and_recent_runs(self):
        run_id = self.claim()["run_id"]
        view = developer.queue_view()
        self.assertEqual(view["queued"], 1)
        self.assertEqual(view["running"], 0)
        self.assertIsInstance(view["worker_capacity"], int)
        self.assertGreaterEqual(view["worker_capacity"], 0)
        self.assertEqual([row["id"] for row in view["recent_runs"]], [run_id])

    def test_scoped_queue_is_verified_inventory_and_excludes_run_secrets(self):
        head = self.git("rev-parse", "HEAD")

        def save(index, tree, decision=None, reviewed=None, workspace=None, status="verified"):
            run_store.save({
                "id": f"{index:032x}", "workspace_id": workspace or self.workspace,
                "status": status, "base_commit": head, "beads_attempt": "private-token",
                "attempts": [{"id": "private-attempt", "verified_tree": tree * 40}],
                "review": {"decision": decision, "verified_tree": (reviewed or tree) * 40},
            })

        save(1, "a", "approved", "b")
        save(2, "b", "changes_requested")
        save(3, "b", "approved")
        save(4, "c")
        save(5, "c", "approved")
        save(6, "d", workspace="foreign")
        save(7, "e", status="failed")
        first = developer.queue_view(self.workspace, limit=1)
        self.assertNotIn("private-", json.dumps(first))
        item, = first["candidates"]
        self.assertTrue(item["conflict"])
        self.assertIsNone(item["review_decision"])
        cursor = first["next_cursor"]
        second = developer.queue_view(self.workspace, cursor)
        conflict, approved = second["candidates"]
        self.assertTrue(conflict["conflict"])
        self.assertIsNone(conflict["review_decision"])
        self.assertEqual(approved["duplicate_count"], 1)
        self.assertEqual(approved["run_id"], f"{5:032x}")
        self.assertEqual(approved["review_decision"], "approved")
        self.assertFalse(approved["stale_base"])
        self.assertIsNone(approved["deployed"])
        self.assertIsNone(second["next_cursor"])
        with self.assertRaisesRegex(ValueError, "workspace_id"):
            developer.queue_view(cursor=cursor)
        save(5, "c", "changes_requested")
        with self.assertRaisesRegex(ValueError, "restart paging"):
            developer.queue_view(self.workspace, cursor)

    def test_validation_rejects_malformed_inputs(self):
        with self.assertRaisesRegex(ValueError, "valid Beads task ID"):
            developer.claim_task("../escape", self.workspace, "mcplab-x", "fixture", ["/usr/bin/python"])
        with self.assertRaisesRegex(ValueError, "agent_id"):
            developer.claim_task(self.TASK, self.workspace, "mcplab-x", "fixture", ["/usr/bin/python"], agent_id="bad label!")
        with self.assertRaisesRegex(ValueError, "verification executable"):
            developer.claim_task(self.TASK, self.workspace, "mcplab-x", "fixture", [])
        with self.assertRaisesRegex(ValueError, "verification executable"):
            developer.claim_task(self.TASK, self.workspace, "mcplab-x", "fixture", ["python\0hidden"])
        with self.assertRaisesRegex(ValueError, "workflow run ID"):
            developer.submit_result("NOT-A-RUN")
        with self.assertRaisesRegex(ValueError, "workspace_id"):
            developer.run_context(self.TASK)
        with self.assertRaisesRegex(ValueError, "workflow run ID or a Beads task ID"):
            developer.run_context("!!!")

    def test_task_context_reads_the_beads_view(self):
        view = developer.run_context(self.TASK, workspace_id=self.workspace)
        self.assertEqual(view["kind"], "task")
        self.assertEqual(view["task"]["id"], self.TASK)

    def test_server_principal_is_process_bound_and_label_free(self):
        principal = developer.server_principal()
        self.assertRegex(principal, r"^mcplab-[0-9a-f]{16}$")
        self.assertEqual(developer.server_principal(), principal)


class CheckExcerptTests(unittest.TestCase):
    def test_failed_unittest_summary_uses_bounded_tail_and_safe_identifiers(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "check.stderr.txt"
            output.write_text(
                "RAW_SECRET_TOKEN /private/path/traceback.py\n" * 4000
                + "FAIL: test_late_case (tests.test_late.TestSuite.test_late_case)\n"
                + "ERROR: test_other (tests.test_late.OtherSuite.test_other)\n"
                + "FAILED (failures=1, errors=1, skipped=12)\n"
            )
            (Path(temporary) / "check.stdout.txt").write_text("unrelated stdout\n" * 4000)
            summary = developer._check_excerpt("a" * 32, {
                "attempts": [{"directory": temporary, "check_exit_code": 1}],
            })
        self.assertIn("exit code 1", summary)
        self.assertIn("1 failures, 1 errors", summary)
        self.assertIn("tests.test_late.TestSuite.test_late_case", summary)
        self.assertIn("tests.test_late.OtherSuite.test_other", summary)
        self.assertNotIn("RAW_SECRET_TOKEN", summary)
        self.assertNotIn("/private/path", summary)
        self.assertNotIn("traceback", summary)

    def test_known_discovery_diagnostics_are_safe_and_actionable(self):
        for marker, reason in (
            ("MCP_LAB_CHECK_DISCOVERY_FAILED", "test discovery failed"),
            ("MCP_LAB_CHECK_NO_TESTS", "no tests discovered"),
            ("MCP_LAB_CHECK_ALL_SKIPPED", "all tests skipped"),
        ):
            with self.subTest(marker=marker):
                summary = developer._unittest_failure_summary(1, "SECRET /private/path\n" + marker + "\n")
                self.assertIn(reason, summary)
                self.assertNotIn("SECRET", summary)
                self.assertNotIn("/private/path", summary)

    def test_portable_failure_summary_never_returns_raw_logs(self):
        cases = [
            (101, "error[E0308]: SECRET /private/path", "Rust compiler codes: E0308"),
            (101, "test result: FAILED. 10 passed; 2 failed; 0 ignored", "10 passed, 2 failed"),
            (1, "=== 2 failed, 8 passed in 1.23s ===", "pytest: 2 failed"),
            (1, "npm error code ERESOLVE", "npm code ERESOLVE"),
            (124, "SECRET", "execution timeout"),
            (137, "SECRET", "process killed"),
        ]
        for code, line, expected in cases:
            with self.subTest(code=code, line=line), tempfile.TemporaryDirectory() as temporary:
                (Path(temporary) / "check.stderr.txt").write_text("SECRET /private/path\n" * 2000 + line + "\n")
                summary = developer._check_excerpt("a" * 32, {"attempts": [{"directory": temporary, "check_exit_code": code}]})
                self.assertIn(expected, summary)
                self.assertNotIn("SECRET", summary)
                self.assertNotIn("/private/path", summary)

    def test_failed_non_unittest_check_has_fixed_generic_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            (Path(temporary) / "check.stdout.txt").write_text(
                "tool exploded with TOKEN_SECRET at /private/file\n"
            )
            summary = developer._check_excerpt("b" * 32, {
                "attempts": [{"directory": temporary, "check_exit_code": 7}],
            })
            missing = developer._check_excerpt("b" * 32, {
                "attempts": [{"directory": str(Path(temporary) / "missing"), "check_exit_code": 7}],
            })
        self.assertEqual(summary, "Check failed (exit code 7).")
        self.assertEqual(missing, "Check failed (exit code 7).")


if __name__ == "__main__":
    unittest.main()
