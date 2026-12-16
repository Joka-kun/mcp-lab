from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp import Client

from mcp_lab import developer, run_store
from mcp_lab.broker import BrokerError
from mcp_lab.orchestrator import cancel_run, get_run, resume_run
from mcp_lab.server import create_server
from mcp_lab.state import register_workspace
from tests.test_developer import FakeBeads, PATCH

_PROFILE = {"worker_image": "mcp-lab:fixture", "check": ["/usr/local/bin/python", "-m", "unittest"]}
_PATCH_DIGEST = hashlib.sha256(PATCH.encode()).hexdigest()


class RebaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git("init", "-qb", "main")
        self.base = self.commit("value.txt", "before\n")
        (self.repo / ".beads").mkdir()
        environment = patch.dict(os.environ, {
            "MCP_LAB_STATE_DIR": str(root / "state"), "MCP_LAB_ROOT": str(root),
            "MCP_LAB_TEST_PROFILES_JSON": json.dumps({"fixture": _PROFILE}),
            "MCP_LAB_DEFAULT_TEST_PROFILE": "fixture",
            "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON": "{}",
            "MCP_LAB_REVIEWER": "/opt/fixture-reviewer",
            "MCP_LAB_DELIVERY_DESTINATIONS": "{}",
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.workspace = register_workspace("local", self.repo).id
        self.beads = FakeBeads()
        self.session = developer.open_agent_session()["session_token"]
        for patcher in (
            patch("mcp_lab.artifacts.component_install_status", return_value=Path(sys.executable)),
            patch("mcp_lab.beads.run_bounded_process", side_effect=self.beads),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True, timeout=10).strip()

    def commit(self, file, content):
        (self.repo / file).write_text(content, encoding="utf-8")
        self.git("add", "--", file)
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", file)
        return self.git("rev-parse", "HEAD")

    def start(self, exit_code=0, candidate=PATCH):
        with developer.session_scope(self.session):
            claim = developer.claim_task(
                self.beads.TASK, self.workspace, developer.server_principal(),
                _PROFILE["worker_image"], _PROFILE["check"],
            )
            self.run_id = claim["run_id"]
            self.token = claim["attempt_id"]
            with patch("mcp_lab.orchestrator._launch", return_value=SimpleNamespace(
                returncode=exit_code, stdout="proof from check", stderr="",
            )):
                developer.submit_patch(self.run_id, self.token, candidate)
        return get_run(self.run_id)

    def args(self, head=None, **changes):
        return {
            "run_id": self.run_id, "attempt_id": self.token,
            "expected_base": self.base, "expected_head": head or self.git("rev-parse", "HEAD"),
            "expected_branch": "main", "expected_revision": 1,
            "expected_candidate_sha256": _PATCH_DIGEST, **changes,
        }

    def rebase(self, **kwargs):
        with developer.session_scope(self.session):
            return developer.rebase_work(**self.args(**kwargs))

    def test_exact_verified_receipt_remains_historical_until_new_check_and_review(self):
        prior = self.start()
        prior["review"] = {
            "decision": "approved", "verified_tree": prior["attempts"][-1]["verified_tree"], "summary": "Old approval",
        }
        run_store.save(prior)
        current = self.commit("unrelated.txt", "new on main\n")
        index_before = (self.repo / ".git/index").read_bytes()
        with patch("mcp_lab.orchestrator._launch") as launch:
            result = self.rebase()
            launch.assert_not_called()
        queued = get_run(self.run_id)
        self.assertEqual((result["status"], result["verified"]), ("queued", False))
        self.assertEqual(result["task_id"], self.beads.TASK)
        self.assertEqual(result["base_commit"], current)
        self.assertEqual(queued["base_rebases"][-1]["review"], prior["review"])
        self.assertEqual(queued["attempts"], [{**prior["attempts"][0], "base_commit": self.base}])
        self.assertNotIn("review", queued)
        self.assertEqual(developer.run_results(self.run_id)["check_excerpt"], "")
        self.assertEqual(run_store.find_submission(self.workspace, prior["request_key"])["id"], self.run_id)
        with self.assertRaises(ValueError):
            self.rebase()
        self.assertEqual(get_run(self.run_id), queued)
        with patch("mcp_lab.orchestrator._launch", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")) as launch:
            verified = resume_run(self.run_id, None, None, recover=True)
            self.assertEqual(launch.call_args.kwargs["expected_tree"], result["proposed_tree"])
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(verified["attempts"][-1]["verified_tree"], result["proposed_tree"])
        self.assertEqual(verified["attempts"][-1]["base_commit"], current)
        self.assertNotIn("rebase_check", verified)
        self.assertNotIn("review", verified)
        with developer.session_scope(self.session):
            with self.assertRaisesRegex(ValueError, "approved review"):
                developer.complete_work(self.run_id, principal=developer.server_principal(), attempt_id=self.token)
        self.assertEqual((self.repo / ".git/index").read_bytes(), index_before)
        self.assertEqual(self.git("rev-parse", "HEAD"), current)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual((self.repo / "value.txt").read_text(), "before\n")

    def test_failed_candidate_admission_and_crash_keep_exact_bytes_and_history(self):
        prior = self.start(exit_code=3)
        self.assertEqual(prior["status"], "failed")
        self.commit("unrelated.txt", "new\n")
        with patch("mcp_lab.run_store.save", side_effect=OSError("interrupted state write")):
            with self.assertRaises(OSError):
                self.rebase()
        self.assertEqual(get_run(self.run_id), prior)
        result = self.rebase()
        with patch("mcp_lab.orchestrator._launch", side_effect=BrokerError("at capacity", code="admission")):
            waiting = resume_run(self.run_id, None, None, recover=True)
        self.assertEqual(waiting["status"], "queued")
        self.assertEqual(len(waiting["attempts"]), 1)
        self.assertEqual(waiting["rebase_check"]["tree"], result["proposed_tree"])
        self.assertEqual(developer.run_results(self.run_id)["check_excerpt"], "")
        with patch("mcp_lab.orchestrator._launch", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")):
            verified = resume_run(self.run_id, None, None, recover=True)
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(verified["attempts"][-1]["verified_tree"], result["proposed_tree"])

    def test_stale_dispatch_does_not_consume_attempt_or_reuse_old_verification(self):
        self.start()
        first_head = self.commit("unrelated.txt", "first\n")
        first = self.rebase()
        second_head = self.commit("unrelated.txt", "second\n")
        with patch("mcp_lab.orchestrator._launch") as launch:
            refused = resume_run(self.run_id, None, None, recover=True)
            launch.assert_not_called()
        self.assertEqual(refused["status"], "failed")
        self.assertEqual(len(refused["attempts"]), 1)
        self.assertNotIn("result_sha256", refused)
        self.assertIn("preconditions changed", developer.run_results(self.run_id)["check_excerpt"])
        with self.assertRaisesRegex(ValueError, "checkpoint changed"):
            self.rebase(expected_base=first_head)
        second = self.rebase(expected_base=first_head, expected_revision=first["checkpoint_revision"])
        replay = get_run(self.run_id)
        self.assertEqual(second["base_commit"], second_head)
        self.assertEqual([row["to_base"] for row in replay["base_rebases"]], [first_head, second_head])
        self.assertEqual(replay["attempts"][0]["base_commit"], self.base)
        self.assertEqual(replay["rebase_check"]["candidate_sha256"], _PATCH_DIGEST)

    def test_head_moved_while_worker_was_running_does_not_verify(self):
        self.start()
        self.commit("unrelated.txt", "first\n")
        self.rebase()

        def run(*args, **kwargs):
            self.commit("unrelated.txt", "second\n")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("mcp_lab.orchestrator._launch", side_effect=run):
            refused = resume_run(self.run_id, None, None, recover=True)
        self.assertEqual(refused["status"], "failed")
        self.assertNotIn("verified_tree", refused["attempts"][-1])
        self.assertNotIn("result_sha256", refused)

    def test_profile_revocation_refuses_dispatch_without_executing_candidate(self):
        self.start()
        self.commit("unrelated.txt", "new\n")
        self.rebase()
        with patch.dict(os.environ, {"MCP_LAB_TEST_PROFILES_JSON": "{}"}), \
                patch("mcp_lab.orchestrator._launch") as launch:
            refused = resume_run(self.run_id, None, None, recover=True)
            launch.assert_not_called()
        self.assertEqual(refused["status"], "failed")
        self.assertEqual(len(refused["attempts"]), 1)

    def test_compare_and_owner_preconditions_do_not_mutate_run(self):
        prior = self.start()
        self.commit("unrelated.txt", "new\n")
        for changed in (
            {"expected_revision": 3},
            {"expected_candidate_sha256": "1" * 64},
            {"expected_head": "1" * len(self.base)},
            {"expected_branch": "elsewhere"},
            {"attempt_id": "expired-token"},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.rebase(**changed)
            self.assertEqual(get_run(self.run_id), prior)
        with patch.object(self.beads, "lease_expires_at", "2000-01-01T00:00:00Z"):
            with self.assertRaisesRegex(ValueError, "live lease"):
                self.rebase()
        self.assertEqual(get_run(self.run_id), prior)
        (self.repo / "untracked.txt").write_text("leave intact\n")
        with self.assertRaisesRegex(ValueError, "clean workspace"):
            self.rebase()
        self.assertEqual(get_run(self.run_id), prior)

    def test_already_present_is_not_verified_again_on_an_empty_patch(self):
        prior = self.start()
        self.commit("value.txt", "after\n")
        with self.assertRaisesRegex(ValueError, "already present"):
            self.rebase()
        self.assertEqual(get_run(self.run_id), prior)

    def test_overlap_is_not_auto_resolved(self):
        prior = self.start()
        self.commit("value.txt", "independent edit\n")
        with self.assertRaisesRegex(ValueError, "overlap"):
            self.rebase()
        self.assertEqual(get_run(self.run_id), prior)

    def test_recorded_publication_and_exhaustion_are_terminal_for_rebase(self):
        prior = self.start()
        self.commit("unrelated.txt", "new\n")
        for field in ("delivery", "local_publication", "beads_outcome"):
            with self.subTest(field=field):
                run_store.save({**prior, field: {"status": "recorded"}})
                with self.assertRaisesRegex(ValueError, "unpublished and unfinished"):
                    self.rebase()
        run_store.save({**prior, "attempts": prior["attempts"] * 3})
        with self.assertRaisesRegex(ValueError, "limit"):
            self.rebase()

    def test_cancelled_run_cannot_be_reactivated_even_with_the_original_token(self):
        self.start(exit_code=3)
        with developer.session_scope(self.session):
            developer.resume_work(self.run_id, principal=developer.server_principal(), attempt_id=self.token)
        cancelled = cancel_run(self.run_id)
        self.commit("unrelated.txt", "new\n")
        with self.assertRaisesRegex(ValueError, "unpublished and unfinished"):
            self.rebase()
        self.assertEqual(get_run(self.run_id), cancelled)

    def test_legacy_preview_without_the_same_recoverable_input_does_not_queue(self):
        prior = self.start()
        directory = Path(prior["attempts"][0]["directory"]).parent
        (directory / "result.patch").write_text(PATCH, encoding="utf-8")
        prior["attempts"][0].pop("input")
        run_store.save(prior)
        self.commit("unrelated.txt", "new\n")
        with self.assertRaisesRegex(ValueError, "no recoverable worker input"):
            self.rebase()
        self.assertEqual(get_run(self.run_id), prior)
        (directory / "candidate.patch").write_text(PATCH.replace("+after", "+unverified"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "does not match the verified candidate"):
            self.rebase()
        self.assertEqual(get_run(self.run_id), prior)

    def test_unreproducible_original_patch_is_not_substituted(self):
        bad = PATCH.replace("-before", "-different")
        original = self.start(candidate=bad)
        self.commit("unrelated.txt", "new\n")
        with self.assertRaisesRegex(ValueError, "cannot replay"):
            self.rebase(expected_candidate_sha256=hashlib.sha256(bad.encode()).hexdigest())
        self.assertEqual(get_run(self.run_id), original)

    async def test_mcp_scope_restricted_profiles_never_run_rebase(self):
        prior = self.start()
        self.commit("unrelated.txt", "new\n")
        request = self.args(session_token=self.session)
        for profile in ({"read_only": True}, {"project_management": True}):
            async with Client(create_server(**profile)) as client:
                self.assertIn("dev_rebase", {tool.name for tool in (await client.list_tools()).tools})
                denied = await client.call_tool("dev_rebase", request)
                self.assertTrue(denied.is_error, denied)
        self.assertEqual(get_run(self.run_id), prior)
        async with Client(create_server()) as client:
            response = await asyncio.wait_for(client.call_tool("dev_rebase", request), timeout=10)
            self.assertFalse(response.is_error, response)
            payload = response.structured_content.get("result", response.structured_content)
            self.assertEqual(payload["status"], "queued")
            self.assertFalse(payload["verified"])
            self.assertNotIn(self.token, json.dumps(payload))
