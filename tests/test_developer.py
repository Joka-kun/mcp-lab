from __future__ import annotations
from tests.helpers import git

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp_lab import developer, projects, run_store
from mcp_lab.orchestrator import _locked_run, get_run
from mcp_lab.resources import RUN_DISK_BYTES, RUN_MEMORY_BYTES, RUN_PIDS_LIMIT, ResourceReport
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
        self.lease_expires_at = "2099-01-01T00:00:00Z"
        self.closed_reason: str | None = None
        self.notes = ""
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
                task["lease_expires_at"] = self.lease_expires_at
            if self.notes:
                task["notes"] = self.notes
            elif self.closed_reason:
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
        if "unclaim" in argv:
            if self.owner != self._actor(argv) or self.owner != argv[argv.index("--if-assignee") + 1]:
                return SimpleNamespace(returncode=1, stdout="")
            self.owner = None
            return SimpleNamespace(returncode=0, stdout="{}")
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
            notes = argv[argv.index("--append-notes") + 1]
            current = (
                "closed" if self.closed_reason
                else "in_progress" if self.owner else "open"
            )
            if self.owner == if_assignee and current == if_status:
                self.closed_reason = notes
                self.notes = (self.notes + "\n" if self.notes else "") + notes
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
        return git(self.repo, *args, timeout=10)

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

    def published_local_run(self):
        verified = self.verified_run()
        run_id = verified["run_id"]
        record = get_run(run_id)
        attempt = record["attempts"][-1]
        tree, base = attempt["verified_tree"], record["base_commit"]
        branch = f"mcp-lab/run-{run_id}-attempt-{attempt['id']}"
        env = {**os.environ, "GIT_INDEX_FILE": str(self.root / "publication.index")}
        for args in (("read-tree", base), ("apply", "--cached", str(self.patch_file))):
            subprocess.run(["git", *args], cwd=self.repo, env=env, check=True, timeout=10)
        written = subprocess.check_output(
            ["git", "write-tree"], cwd=self.repo, env=env, text=True, timeout=10,
        ).strip()
        self.assertEqual(written, tree)
        commit = self.git("-c", "user.name=Test", "-c", "user.email=test@example.test",
                          "commit-tree", tree, "-p", base, "-m", "Reviewed local branch")
        self.git("update-ref", f"refs/heads/{branch}", commit)
        receipt = {"workspace_id": self.workspace, "attempt_id": attempt["id"],
                   "branch": branch, "commit_sha": commit, "base_commit": base, "tree_sha": tree}
        with _locked_run(run_id) as (directory, run):
            run["review"] = {"decision": "approved", "verified_tree": tree, "summary": "ok"}
            run["local_publication"] = {**receipt, "status": "published", "worktree_modified": False,
                                        "index_modified": False, "conflicts_checked": True}
            from mcp_lab.orchestrator import _save
            _save(directory, run)
        return verified, receipt

    def test_complete_rejects_missing_or_moved_published_local_branch(self):
        verified, receipt = self.published_local_run()
        ref = f"refs/heads/{receipt['branch']}"
        self.git("update-ref", ref, receipt["base_commit"])
        for operation in ("moved", "delete", "similarly_named_tag"):
            if operation == "delete":
                self.git("update-ref", "-d", ref)
            elif operation == "similarly_named_tag":
                self.git("update-ref", f"refs/tags/{ref}", receipt["commit_sha"])
            with self.assertRaisesRegex(ValueError, "local publication evidence"):
                developer.complete_work(verified["run_id"], principal="mcplab-session-a",
                                        attempt_id=verified["attempt_id"])
            self.assertFalse(self.beads.closed_reason)
            self.assertNotIn("beads_outcome", get_run(verified["run_id"]))

    def test_complete_records_integrated_local_commit_after_cleanup_of_branch(self):
        verified, receipt = self.published_local_run()
        self.git("merge", "--ff-only", receipt["commit_sha"])
        self.git("update-ref", "-d", f"refs/heads/{receipt['branch']}")
        result = developer.complete_work(verified["run_id"], principal="mcplab-session-a",
                                         attempt_id=verified["attempt_id"])
        self.assertEqual(result["beads_outcome"]["local_publication"], receipt)

    def test_complete_does_not_accept_wrong_local_tree_or_extra_parent(self):
        verified, receipt = self.published_local_run()
        ref = f"refs/heads/{receipt['branch']}"
        for tree, parents in (
            (self.git("rev-parse", "HEAD^{tree}"), ("-p", receipt["base_commit"])),
            (receipt["tree_sha"], ("-p", receipt["base_commit"], "-p", receipt["commit_sha"])),
        ):
            wrong = self.git("-c", "user.name=Test", "-c", "user.email=test@example.test",
                             "commit-tree", tree, *parents, "-m", "Not the reviewed publication")
            self.git("update-ref", ref, wrong)
            with _locked_run(verified["run_id"]) as (directory, run):
                run["local_publication"]["commit_sha"] = wrong
                from mcp_lab.orchestrator import _save
                _save(directory, run)
            with self.assertRaisesRegex(ValueError, "local publication evidence"):
                developer.complete_work(verified["run_id"], principal="mcplab-session-a",
                                        attempt_id=verified["attempt_id"])
            self.assertFalse(self.beads.closed_reason)

    def test_inline_patch_forwards_validated_bytes_without_intermediate_file(self):
        run_id = "a" * 32
        owner = developer.server_principal()
        run = {"beads_attempt": "token", "beads_principal": owner}
        payload = "diff --git a/value.txt b/value.txt\n+é\n"
        with (
            patch("mcp_lab.developer.get_run", return_value=run),
            patch("mcp_lab.developer.submit_result", return_value={"status": "verified"}) as submit,
            patch("tempfile.mkstemp", side_effect=AssertionError("unnecessary temporary file")),
        ):
            self.assertEqual(developer.submit_patch(run_id, "token", payload), {"status": "verified"})
            submit.assert_called_once_with(
                run_id, patch_content=payload.encode("utf-8"), principal=owner, attempt_id="token",
            )
            submit.reset_mock()
            for invalid in ("", "not a diff", "diff --git a/x b/x\x00", "diff --git " + "x" * (2 * 1024 * 1024)):
                with self.assertRaises(ValueError):
                    developer.submit_patch(run_id, "token", invalid)
            with self.assertRaises(ValueError):
                developer.submit_patch(run_id, "wrong", payload)
            submit.assert_not_called()

    def test_verified_submission_replays_only_the_exact_patch(self):
        keys = self.verified_run(developer.server_principal())
        with (
            patch.dict(os.environ, {"MCP_LAB_REVIEWER": "/opt/reviewer"}),
            patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
                stdout='{"decision":"approved","summary":"ok"}', stderr="", returncode=0,
            )) as launch,
        ):
            for approved in (False, True):
                if approved:
                    self.assertEqual(developer.review_work(**keys)["decision"], "approved")
                prior = get_run(keys["run_id"])
                replay = developer.submit_patch(**keys, patch_content=PATCH)
                self.assertEqual(replay["verified_tree"], prior["attempts"][-1]["verified_tree"])
                with self.assertRaisesRegex(ValueError, "different candidate"):
                    developer.submit_patch(**keys, patch_content=PATCH.replace("+after", "+new"))
                self.assertEqual(get_run(keys["run_id"]), prior)
            launch.assert_called_once()

    def test_deferred_revision_does_not_report_the_previous_verified_tree(self):
        from mcp_lab.broker import BrokerError

        keys = self.verified_run(developer.server_principal())
        prior = developer.run_results(keys["run_id"])["attempts"]
        with (
            patch.dict(os.environ, {"MCP_LAB_REVIEWER": "/opt/reviewer"}),
            patch("mcp_lab.docker_worker.launch", side_effect=[
                SimpleNamespace(stdout='{"decision":"changes_requested","summary":"revise"}', stderr="", returncode=0),
                BrokerError("busy", code="admission"),
            ]),
        ):
            self.assertEqual(developer.review_work(**keys)["decision"], "changes_requested")
            deferred = developer.submit_patch(**keys, patch_content=PATCH.replace("+after", "+new"))
        self.assertEqual(deferred["status"], "queued")
        self.assertIsNone(deferred["attempt"])
        self.assertIsNone(deferred["verified_tree"])
        self.assertEqual(developer.run_results(keys["run_id"])["attempts"], prior)
        self.assertEqual(developer.run_context(keys["run_id"])["handoff"]["tool"], "dev_results")

    def test_submit_during_verification_explains_how_to_send_a_new_patch(self):
        owner = developer.server_principal()
        claim = self.claim(owner)
        with _locked_run(claim["run_id"]):
            with self.assertRaisesRegex(ValueError, "dev_results.*dev_submit_patch"):
                developer.submit_patch(claim["run_id"], claim["attempt_id"], PATCH)

    def test_claim_infers_unique_project_and_passes_profile_memory(self):
        project = projects.attach_project("local", path=self.repo, repository=None, remote=None)
        with patch.object(projects, "list_projects", side_effect=AssertionError("unexpected registry scan")):
            first = developer.claim_task(
                self.TASK, self.workspace, "mcplab-session-a", "fixture",
                ["/usr/local/bin/python"], executor="/opt/fixture", memory_bytes=2048,
            )
        stored = get_run(first["run_id"])
        self.assertEqual(stored["project_id"], project.id)
        self.assertEqual(stored["resource_memory_bytes"], 2048)
        context = developer.run_context(first["run_id"])
        self.assertEqual(context["project_id"], project.id)
        self.assertEqual(context["status"], "queued")
        self.assertEqual(context["handoff"], {
            "tool": "dev_results", "run_id": first["run_id"],
            "task_id": self.TASK, "workspace_id": self.workspace,
            "project_id": project.id, "base_commit": stored["base_commit"],
            "spec_change": None,
        })

    def test_project_mismatch_and_ambiguity_fail_before_beads_claim(self):
        other = SimpleNamespace(id="other-project", workspace_id="another-workspace")
        with patch("mcp_lab.projects.get_project", return_value=other):
            with self.assertRaisesRegex(ValueError, "different workspace"):
                self.claim(project_id="other-project")
        self.assertFalse(self.beads.commands("--claim"))
        candidates = [
            SimpleNamespace(id="project-a", workspace_id=self.workspace),
            SimpleNamespace(id="project-b", workspace_id=self.workspace),
        ]
        with patch.object(projects, "projects_for_workspace", return_value=candidates):
            with self.assertRaisesRegex(ValueError, "multiple registered projects"):
                self.claim()
        self.assertFalse(self.beads.commands("--claim"))

    def test_standalone_claim_stays_unbound_after_project_attachment(self):
        projects.attach_project("Other", path=None, repository="owner/other", remote=None)
        first = self.claim()
        self.assertIsNone(get_run(first["run_id"]).get("project_id"))
        project = projects.attach_project("local", path=self.repo, repository=None, remote=None)
        self.beads.lease_expired = True
        with self.assertRaisesRegex(ValueError, "explicit project conflicts"):
            self.claim("mcplab-session-b", project_id=project.id)
        second = self.claim("mcplab-session-b")
        self.assertEqual(second["run_id"], first["run_id"])
        self.assertIsNone(get_run(second["run_id"]).get("project_id"))

    def test_reclaim_preserves_submission_project_and_memory(self):
        project = projects.attach_project("local", path=self.repo, repository=None, remote=None)
        with patch.object(projects, "projects_for_workspace", side_effect=AssertionError("unexpected inference")):
            first = self.claim(project_id=project.id, memory_bytes=4096)
            self.beads.lease_expired = True
            second = self.claim("mcplab-session-b", memory_bytes=8192)
        self.assertEqual(second["status"], "reclaimed")
        stored = get_run(first["run_id"])
        self.assertEqual(stored["project_id"], project.id)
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

    def test_review_only_completion_locks_approval_and_remains_retryable(self):
        owner = developer.server_principal()
        verified = self.verified_run(owner)
        run_id = verified["run_id"]
        with (
            patch.dict(os.environ, {"MCP_LAB_REVIEWER": "/opt/reviewer"}),
            patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
                stdout='{"decision":"approved","summary":"ok"}', stderr="", returncode=0,
            )) as launch,
        ):
            self.assertEqual(developer.review_work(**verified)["decision"], "approved")
            # Native close may succeed before the local outcome commits.
            with patch("mcp_lab.orchestrator._save", side_effect=OSError("interrupted outcome")):
                with self.assertRaisesRegex(OSError, "interrupted outcome"):
                    developer.complete_work(**verified, principal=owner)
            self.assertTrue(self.beads.closed_reason)
            self.assertNotIn("beads_outcome", get_run(run_id))
            launch.return_value.stdout = '{"decision":"changes_requested","summary":"late"}'
            with self.assertRaisesRegex(ValueError, "not ready"):
                developer.review_work(**verified)
            closed = developer.complete_work(**verified, principal=owner)
            receipt = get_run(run_id)
            with self.assertRaisesRegex(ValueError, "review is locked"):
                developer.review_work(**verified)
            launch.assert_called_once()
            self.assertEqual(get_run(run_id), receipt)
            self.assertEqual(developer.complete_work(**verified, principal=owner), closed)

    def test_workspace_profile_cache_keys_include_available_profiles(self):
        cache = developer._workspace_profile_default_cached
        cache.cache_clear()
        self.addCleanup(cache.cache_clear)
        raw = json.dumps({self.workspace: "small"})
        with patch.dict(os.environ, {"MCP_LAB_WORKSPACE_TEST_PROFILES_JSON": raw}):
            profiles = {"basic": {}, "small": {}}
            self.assertEqual(
                developer._workspace_profile_default(self.workspace, "basic", profiles),
                "small",
            )
            self.assertEqual(
                developer._workspace_profile_default(self.workspace, "basic", profiles),
                "small",
            )
            self.assertEqual(cache.cache_info().hits, 1)
            with self.assertRaisesRegex(ValueError, "approved profiles"):
                developer._workspace_profile_default(
                    self.workspace, "basic", {"basic": {}}
                )
            self.assertEqual(cache.cache_info().misses, 2)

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

    def test_failed_first_admission_releases_only_the_new_claim(self):
        for stage in ("beads_service.owned_request", "start_run"):
            with self.subTest(stage=stage), patch("mcp_lab.developer." + stage, side_effect=OSError("failure")):
                with self.assertRaisesRegex(OSError, "failure"):
                    self.claim()
                self.assertIsNone(self.beads.owner)
                self.assertIsNone(run_store.find_submission(self.workspace, f"beads:{self.TASK}"))
        self.assertEqual(len(self.beads.commands("unclaim", "--if-assignee", "mcplab-session-a")), 2)
        self.assertEqual(self.claim("mcplab-session-b")["status"], "claimed")

    def test_failed_admission_never_releases_an_existing_or_transferred_lease(self):
        self.beads.owner = "mcplab-session-a"
        with patch("mcp_lab.developer.start_run", side_effect=ValueError("invalid input")):
            with self.assertRaisesRegex(ValueError, "invalid input"):
                self.claim()
        self.assertEqual(self.beads.owner, "mcplab-session-a")
        self.beads.owner = None

        def transferred(*args, **kwargs):
            self.beads.owner = "mcplab-session-b"
            raise OSError("failure")

        with patch("mcp_lab.developer.start_run", side_effect=transferred):
            with self.assertRaisesRegex(OSError, "failure"):
                self.claim()
        self.assertEqual(self.beads.owner, "mcplab-session-b")
        self.assertFalse(self.beads.commands("unclaim"))

    def test_lost_start_response_does_not_release_a_durable_run(self):
        real_start = developer.start_run

        def lost(*args, **kwargs):
            real_start(*args, **kwargs)
            raise OSError("response lost")

        with patch("mcp_lab.developer.start_run", side_effect=lost):
            with self.assertRaisesRegex(OSError, "response lost"):
                self.claim()
        self.assertFalse(self.beads.commands("unclaim"))
        stored = run_store.find_submission(self.workspace, f"beads:{self.TASK}")
        self.assertEqual(self.claim()["run_id"], stored["id"])

    def test_failed_release_preserves_the_original_admission_error(self):
        with (
            patch("mcp_lab.developer.start_run", side_effect=ValueError("invalid input")),
            patch("mcp_lab.beads.release", side_effect=OSError("cleanup error")),
        ):
            with self.assertRaisesRegex(ValueError, "invalid input") as error:
                self.claim()
        self.assertIn("dev_context", error.exception.__notes__[0])

    def test_transfer_before_initial_token_prevents_grant(self):
        with patch("mcp_lab.beads.owner_of", return_value="another"):
            with self.assertRaisesRegex(ValueError, "ownership transferred"):
                self.claim()
        stored = run_store.find_submission(self.workspace, f"beads:{self.TASK}")
        self.assertNotIn("beads_attempt", stored)
        self.assertFalse(self.beads.commands("unclaim"))

    def test_maximum_native_task_preserves_all_requirements(self):
        request = "T" * 256 + "\n\n" + "Ж" * 20_000
        with patch("mcp_lab.beads.owned_request", return_value=request):
            run = self.claim()
        self.assertEqual(get_run(run["run_id"])["request"], request)
        with self.assertRaisesRegex(ValueError, "16000"):
            developer.start_run(self.workspace, request, ["/usr/bin/python"], worker_image="fixture")

    def test_concurrent_same_session_retry_cannot_rotate_an_inflight_token(self):
        real_record = developer._record_ownership

        def record(*args, **kwargs):
            stored, checkpoint = real_record(*args, **kwargs)
            with self.assertRaisesRegex(ValueError, "dev_claim already in progress"):
                self.claim()
            return stored, checkpoint

        with patch("mcp_lab.developer._record_ownership", side_effect=record):
            result = self.claim()
        self.assertEqual(get_run(result["run_id"])["beads_attempt"], result["attempt_id"])

    def test_crash_between_claim_and_run_recovers_by_reclaim(self):
        with patch("mcp_lab.developer.start_run", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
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
        published = {**approved, "delivery": {"tree": tree, "pull_request": {"url": "https://github.com/x/y/pull/1"}}}
        completed = {**published, "beads_outcome": {"task_id": self.TASK}}
        cases = [
            ({"status": "awaiting_candidate"}, "dev_submit_patch", "dev_claim"),
            ({"status": "queued"}, "dev_results", "dev_results"),
            ({"status": "running"}, "dev_results", "dev_results"),
            ({"status": "failed"}, "dev_resume", "dev_claim"),
            ({"status": "failed", "attempts": [{}, {}, {}]}, "dev_results", "dev_results"),
            ({"status": "failed", "attempts": [], "error": "resource impossible"}, "dev_results", "dev_results"),
            ({"status": "interrupted"}, "dev_resume", "dev_claim"),
            ({"status": "unknown"}, "dev_results", "dev_results"),
            ({"status": "verified", "review": {"decision": "approved"}}, "dev_results", "dev_results"),
            (verified, "dev_review", "dev_claim"),
            ({**verified, "review": {"decision": "changes_requested", "verified_tree": tree}},
             "dev_submit_patch", "dev_claim"),
            ({**approved, "attempts": [{"verified_tree": "e" * 64}]}, "dev_review", "dev_claim"),
            (approved, "dev_publish_preview", "dev_publish_preview"),
            (published, "dev_results", "dev_results"),
            ({**approved, "delivery": {"tree": "f" * 64, "pull_request": {"number": 2}}},
             "dev_results", "dev_results"),
            ({**approved, "local_publication": {"status": "published", "tree_sha": tree}}, "dev_results", "dev_results"),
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

    def test_search_only_projects_exact_submissions_onto_native_page(self):
        source = [
            {"id": "untouched", "title": "Unbound", "status": "open"},
            {"id": self.TASK, "title": "Original", "status": "in_progress"},
            {"id": "mismatch", "title": "Other", "status": "open"},
        ]
        other_workspace = register_workspace("other", self.root).id
        for i, (workspace_id, key, task, status) in enumerate((
            (self.workspace, self.TASK, self.TASK, "verified"),
            (other_workspace, self.TASK, self.TASK, "failed"),
            (self.workspace, "mismatch", "wrong", "verified"),
            (self.workspace, "not-in-page", "not-in-page", "verified"),
        )):
            run_store.save({
                "id": f"{i:032x}", "status": status, "workspace_id": workspace_id, "attempts": [],
                "request_key": "beads:" + key, "beads_task": task, "beads_attempt": "private-token",
            })
        with patch("mcp_lab.beads.search_tasks", return_value=source) as native:
            results = developer.search_tasks(self.workspace, "filter", limit=3, offset=10, brief=True)
        self.assertEqual(native.call_args.kwargs["offset"], 10)
        self.assertEqual([row["id"] for row in results], [row["id"] for row in source])
        self.assertEqual(results[1]["run"], {"id": "0" * 32, "status": "verified"})
        self.assertNotIn("run", results[0])
        self.assertNotIn("run", results[2])
        self.assertNotIn("private-token", repr(results))

    def test_bead_handoff_reports_every_execution_stage_without_writes(self):
        principal = "mcplab-session-a"
        verified = self.verified_run(principal)
        heartbeats = len(self.beads.commands("heartbeat"))
        original = get_run(verified["run_id"])
        tree = original["attempts"][-1]["verified_tree"]
        approved = {"decision": "approved", "verified_tree": tree}
        pr = {"url": "https://github.com/example/project/pull/1", "draft": True}
        cases = [
            ({"status": "awaiting_candidate"}, "awaiting_candidate", "dev_submit_patch"),
            ({"status": "queued"}, "queued", "dev_results"),
            ({"status": "running"}, "running", "dev_results"),
            ({"status": "failed"}, "failed", "dev_resume"),
            ({"status": "failed", "attempts": [{}] * 3}, "failed", "dev_results"),
            ({"status": "interrupted"}, "interrupted", "dev_resume"),
            ({"status": "cancelled"}, "cancelled", "dev_results"),
            ({}, "needs_review", "dev_review"),
            ({"review": {"decision": "running"}}, "review_running", "dev_results"),
            ({"review": {"decision": "changes_requested", "verified_tree": tree}},
             "changes_requested", "dev_submit_patch"),
            ({"review": approved}, "needs_publication_approval", "dev_publish_preview"),
            ({"review": approved, "delivery": {"branch": "old-intent"}},
             "publication_pending", "dev_results"),
            ({"review": approved, "delivery": {"tree": tree, "pull_request": pr}},
             "pr_recorded", "dev_results"),
            ({"review": approved, "delivery": {"tree": "wrong", "pull_request": pr}},
             "publication_conflict", "dev_results"),
            ({"beads_outcome": {"task_id": self.TASK}}, "closed", "dev_results"),
        ]
        for fields, stage, tool in cases:
            with self.subTest(stage=stage):
                stored = {**original, **fields}
                run_store.save(stored)
                with run_store._database() as db:
                    before = db.execute("SELECT COUNT(*) FROM workflow_events").fetchone()[0]
                context = developer.run_context(self.TASK, principal=principal, workspace_id=self.workspace)
                self.assertEqual(context["task"]["status"], "in_progress")
                self.assertEqual(context["run"]["id"], verified["run_id"])
                self.assertEqual(context["handoff"]["stage"], stage)
                self.assertEqual(context["handoff"]["tool"], tool)
                self.assertEqual(context["run"]["status"], stored["status"])
                self.assertNotIn(verified["attempt_id"], repr(context))
                if stage == "pr_recorded":
                    self.assertIsNone(context["handoff"]["merged"])
                    self.assertIsNone(context["handoff"]["deployed"])
                with run_store._database() as db:
                    after = db.execute("SELECT COUNT(*) FROM workflow_events").fetchone()[0]
                self.assertEqual(after, before)
        self.assertEqual(len(self.beads.commands("heartbeat")), heartbeats)
        self.assertFalse(self.beads.commands("unclaim"))

    def test_verified_task_handoff_requires_live_matching_native_owner_and_base(self):
        principal = "mcplab-session-a"
        verified = self.verified_run(principal)

        def context(caller=principal, **options):
            return developer.run_context(self.TASK, principal=caller, workspace_id=self.workspace, **options)

        self.assertEqual(context()["handoff"]["tool"], "dev_review")
        for hint in (context("another")["handoff"], context(can_write=False)["handoff"]):
            self.assertEqual(hint["stage"], "needs_review")
            self.assertEqual(hint["tool"], "dev_results")
        self.beads.lease_expires_at = "unparseable"
        self.assertEqual(context()["handoff"]["tool"], "dev_results")
        self.beads.lease_expires_at = "2000-01-01T00:00:00Z"
        self.assertEqual(context()["handoff"]["tool"], "dev_claim")
        self.beads.owner = None
        reopened = context()
        self.assertEqual(reopened["task"]["status"], "open")
        self.assertEqual(reopened["run"]["id"], verified["run_id"])
        self.assertEqual(reopened["handoff"]["tool"], "dev_claim")
        self.assertEqual(reopened["handoff"]["after_claim"], "dev_review")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "--allow-empty", "-qm", "move")
        stale = context()["handoff"]
        self.assertTrue(stale["stale_base"])
        self.assertEqual(stale["stage"], "needs_review")
        self.assertEqual(stale["tool"], "dev_results")
        self.beads.closed_reason = "closed outside the coordinator"
        self.assertEqual(context()["handoff"]["stage"], "closed")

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

    def test_expired_handoff(self):
        def claim():
            return developer.claim_task(
                self.TASK, self.workspace, developer.server_principal(), "fixture",
                ["/usr/local/bin/python", "-m", "pytest"],
            )

        with developer.session_scope(developer.open_agent_session()["session_token"]):
            first = claim()
            run_id, token = first["run_id"], first["attempt_id"]
            draft = PATCH + "é" * 5000
            saved = developer.handoff(run_id, token, "save", progress="Tests added",
                                      next_step="Fix parser", patch=draft)
            self.assertEqual(saved["revision"], 1)
            with self.assertRaisesRegex(ValueError, "revision"):
                developer.handoff(run_id, token, "save", progress="stale", next_step="retry")
            with self.assertRaisesRegex(ValueError, "confirm"):
                developer.handoff(run_id, token, "release", expected_revision=1)
            self.assertNotIn("Fix parser", str(developer.run_context(run_id)))
            with patch("mcp_lab.developer._save", side_effect=OSError("interrupted save")):
                with self.assertRaises(OSError):
                    developer.handoff(run_id, token, "save", expected_revision=1,
                                      progress="Change", next_step="Test", patch=PATCH)
            with self.assertRaisesRegex(ValueError, "credentials"):
                developer.handoff(run_id, token, "save", expected_revision=1, progress=token, next_step="Test")
        with developer.session_scope(developer.open_agent_session()["session_token"]):
            with self.assertRaisesRegex(ValueError, "another session"):
                developer.handoff(run_id, token, "read")
            self.beads.lease_expired = True
            second = claim()
            self.assertEqual(second["run_id"], run_id)
            self.assertEqual(second["checkpoint"]["next_step"], "Fix parser")
            with self.assertRaisesRegex(ValueError, "no longer current"):
                developer.handoff(run_id, token, "read")
            current = second["attempt_id"]
            restored = developer.handoff(run_id, current, "read")
            self.assertEqual(restored["next_step"], "Fix parser")
            page = restored["draft"]
            with self.assertRaisesRegex(ValueError, "continuation"):
                developer.handoff(run_id, current, "read", page_offset=page["next_offset"])
            tail = developer.handoff(run_id, current, "read", page_offset=page["next_offset"],
                                     expected_payload_sha256=page["payload_sha256"])["draft"]
            import base64
            self.assertEqual(base64.b64decode(page["data"]) + base64.b64decode(tail["data"]), draft.encode())
            with patch("mcp_lab.beads.release", side_effect=ValueError("native conflict")):
                with self.assertRaisesRegex(ValueError, "native conflict"):
                    developer.handoff(run_id, current, "release", expected_revision=1, confirmed=True)
            with self.assertRaisesRegex(ValueError, "no ownership token"):
                developer.handoff(run_id, current, "read")

    def test_claim_without_inputs_awaits_an_external_candidate(self):
        first = developer.claim_task(
            self.TASK, self.workspace, "mcplab-session-a", "fixture",
            ["/usr/local/bin/python", "-m", "pytest"],
        )
        self.assertEqual(first["status"], "claimed")
        self.assertEqual(first["run_status"], "awaiting_candidate")
        self.assertEqual(first["handoff"]["tool"], "dev_submit_patch")
        self.assertFalse(first["handoff"]["stale_base"])
        with self.assertRaisesRegex(ValueError, "dev_submit_patch"):
            developer.resume_work(first["run_id"], principal=first["agent_id"], attempt_id=first["attempt_id"])
        self.assertRegex(first["attempt_id"], r"[0-9a-f]{32}")
        stored = get_run(first["run_id"])
        self.assertEqual(stored["status"], "awaiting_candidate")
        self.assertEqual(stored["beads_principal"], "mcplab-session-a")
        self.assertEqual(stored["beads_task"], self.TASK)

    def test_stale_reclaim_directs_both_surfaces_to_evidence(self):
        def claim():
            return developer.claim_task(self.TASK, self.workspace, "owner", "fixture", ["/usr/bin/python"])

        first = claim()
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "--allow-empty", "-qm", "move")
        again = claim()
        self.assertEqual(first["run_id"], again["run_id"])
        for result in (again, developer.run_context(first["run_id"], principal="owner")):
            self.assertTrue(result["handoff"]["stale_base"])
            self.assertEqual(result["handoff"]["tool"], "dev_results")

    def test_cancelled_and_closed_runs_do_not_gain_fresh_ownership_or_heartbeats(self):
        first = self.claim()
        before = len(self.beads.calls)
        for fields in ({"status": "cancelled"}, {"status": "verified", "beads_outcome": {"task_id": self.TASK}}):
            with _locked_run(first["run_id"]) as (_, run):
                run.update(fields)
                run_store.save(run)
            with self.assertRaisesRegex(ValueError, "dev_results"):
                self.claim()
            with self.assertRaisesRegex(ValueError, "dev_results"):
                developer.heartbeat_work(first["run_id"], principal=first["agent_id"], attempt_id=first["attempt_id"])
        self.assertEqual(len(self.beads.calls), before)

    def test_complete_work_requires_the_current_owner(self):
        verified, local_receipt = self.published_local_run()
        run_id, token = verified["run_id"], verified["attempt_id"]
        tree, base_commit = local_receipt["tree_sha"], local_receipt["base_commit"]
        local_branch, local_commit = local_receipt["branch"], local_receipt["commit_sha"]
        from mcp_lab.orchestrator import _save
        # A receipt from another workspace must never close this workspace's task.
        with _locked_run(run_id) as (directory, run):
            run["local_publication"]["workspace_id"] = "other-workspace"
            _save(directory, run)
        with self.assertRaisesRegex(ValueError, "local publication receipt"):
            developer.complete_work(run_id, principal="mcplab-session-a", attempt_id=token)
        self.assertFalse(self.beads.closed_reason)
        with _locked_run(run_id) as (directory, run):
            run["local_publication"]["workspace_id"] = local_receipt["workspace_id"]
            _save(directory, run)
        # A missing or superseded token is refused, never bypassed.
        with self.assertRaisesRegex(ValueError, "required"):
            developer.complete_work(run_id, principal="mcplab-session-a")
        with self.assertRaisesRegex(ValueError, "no longer current"):
            developer.complete_work(run_id, principal="mcplab-session-a", attempt_id="0" * 32)
        # The native close is a CAS update: a transferred owner fails the
        # precondition and the task is left untouched for the new owner.
        self.beads.owner = "mcplab-session-x"
        self.beads.notes = "Prior engineering evidence"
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
        expected_notes = "Prior engineering evidence\n" + result["beads_outcome"]["reason"]
        self.assertEqual(self.beads.notes, expected_notes)
        self.git("update-ref", "-d", f"refs/heads/{local_branch}")
        repeated = developer.complete_work(run_id, principal="mcplab-session-a", attempt_id=token)
        self.assertEqual(repeated["beads_outcome"], result["beads_outcome"])
        self.assertEqual(self.beads.notes, expected_notes)
        self.beads.notes += "\nDifferent outcome"
        with self.assertRaisesRegex(ValueError, "different outcome"):
            developer.complete_work(run_id, principal="mcplab-session-a", attempt_id=token)

    def test_queue_view_reports_depth_capacity_and_recent_runs(self):
        run_id = self.claim()["run_id"]
        view = developer.queue_view()
        self.assertEqual(view["queued"], 1)
        self.assertEqual(view["running"], 0)
        self.assertIsInstance(view["worker_capacity"], int)
        self.assertGreaterEqual(view["worker_capacity"], 0)
        self.assertEqual([row["id"] for row in view["recent_runs"]], [run_id])
        self.assertEqual(view["failure_counts"], {})

    def test_capacity_view_reprobes_and_counts_each_profile_independently(self):
        basic = {"worker_image": "fixture", "check": ["/bin/test"]}
        profiles = {
            "basic": basic,
            "small": {**basic, "cpus": 0.25, "memory_bytes": RUN_MEMORY_BYTES // 2},
            "large": {**basic, "cpus": 1.5, "memory_bytes": RUN_MEMORY_BYTES * 3},
        }
        available = {"workers": None, "cpus": 8, "memory_bytes": 16 * RUN_MEMORY_BYTES,
                     "pids": 32 * RUN_PIDS_LIMIT}
        snapshot = {"status": "ok", "current": {"cpus": 0.5}, "effective_worker_slots": 0}
        cases = (
            ({}, 1.25, 32, (0, 3, 0)),  # host quota minus reserved CPU
            ({"cpus": 0.75}, 8, 32, (0, 3, 0)),  # already net, not 0.75 - 0.5
            ({"memory_bytes": 4 * RUN_MEMORY_BYTES}, 8, 32, (4, 8, 1)),
            ({"pids": 3 * RUN_PIDS_LIMIT - 1}, 8, 32, (2, 2, 2)),
            ({"workers": 1}, 8, 32, (1, 1, 1)),
            ({"workers": 0}, 8, 32, (0, 0, 0)),
            ({}, 8, 0, (0, 0, 0)),
        )
        with (
            patch.dict(os.environ, {"MCP_LAB_TEST_PROFILES_JSON": json.dumps(profiles),
                                   "MCP_LAB_DEFAULT_TEST_PROFILE": "basic",
                                   "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON": json.dumps({self.workspace: "small"})}),
            patch("mcp_lab.developer.report") as host,
            patch("mcp_lab.broker.query_broker_capacity", return_value=snapshot) as broker,
        ):
            for change, cpu, disk, expected in cases:
                with self.subTest(change=change, cpu=cpu, disk=disk):
                    snapshot["available"] = {**available, **change}
                    host.return_value = ResourceReport(cpu, 16 * RUN_MEMORY_BYTES, disk * RUN_DISK_BYTES)
                    view = developer.queue_view(self.workspace, view="capacity")
                    self.assertEqual(view["default_profile_id"], "small")
                    self.assertEqual(view["unknown_sources"], [])
                    self.assertEqual(view["standard_worker_slots"], expected[0])
                    self.assertEqual(view["profile_slots"], dict(zip(profiles, expected, strict=True)))
            self.assertEqual((host.call_count, broker.call_count), (len(cases), len(cases)))

    def test_capacity_view_does_not_guess_from_partial_or_stale_evidence(self):
        profiles = {"basic": {"worker_image": "fixture", "check": ["/bin/test"]}}
        fresh = {"status": "ok", "current": {"cpus": 0},
                 "available": {"workers": None, "cpus": 2, "pids": 128, "memory_bytes": 2**30}}
        with (
            patch.dict(os.environ, {"MCP_LAB_TEST_PROFILES_JSON": json.dumps(profiles),
                                   "MCP_LAB_DEFAULT_TEST_PROFILE": ""}),
            patch("mcp_lab.developer.report", return_value=ResourceReport(4, 2**31, 2**31)) as host,
            patch("mcp_lab.broker.query_broker_capacity") as broker,
        ):
            for health in (
                None, {"status": "ok", "effective_worker_slots": 4},
                {**fresh, "status": "stale"}, {**fresh, "available": {"cpus": 2}},
                {**fresh, "current": {}}, {**fresh, "stale": True},
                {**fresh, "available": {**fresh["available"], "cpus": float("nan")}},
            ):
                broker.return_value = health
                view = developer.queue_view(self.workspace, view="capacity")
                self.assertEqual(view["unknown_sources"], ["broker"])
                self.assertEqual(view["profile_slots"], {"basic": None})
                self.assertIsNone(view["standard_worker_slots"])
            broker.return_value = fresh
            host.return_value = ResourceReport(None, 2**31, 2**31)
            view = developer.queue_view(self.workspace, view="capacity")
            self.assertEqual(view["unknown_sources"], ["host"])
            self.assertIsNone(view["standard_worker_slots"])
            host.side_effect = OSError("private diagnostic")
            fresh["available"]["pids"] = 0
            view = developer.queue_view(self.workspace, view="capacity")
            self.assertEqual(view["profile_slots"]["basic"], 0)
            self.assertNotIn("private", json.dumps(view))

    def test_capacity_requires_a_registered_workspace_without_paging(self):
        with patch("mcp_lab.broker.query_broker_capacity") as probe:
            for args in ((), ("unknown",), (self.workspace, "cursor"), (self.workspace, None, 1)):
                with self.assertRaises(ValueError):
                    developer.queue_view(*args, view="capacity")
            probe.assert_not_called()

    def test_queue_orders_unique_runs_by_last_activity_before_applying_limit(self):
        first = {"id": "a" * 32, "workspace_id": self.workspace, "status": "queued", "attempts": []}
        second = {**first, "id": "b" * 32}
        run_store.save(first)
        run_store.save(second)
        run_store.save({**first, "status": "running"})
        run_store.save({**first, "status": "verified"})
        with patch("mcp_lab.developer.RECENT_RUN_LIMIT", 2):
            view = developer.queue_view()
        self.assertEqual(view["counts"], {"queued": 1, "verified": 1})
        self.assertEqual([row["id"] for row in view["recent_runs"]], [first["id"], second["id"]])

    def test_queue_classifies_failed_runs_without_rewriting_history(self):
        examples = [
            {"error": "resource request is impossible: private detail"},
            {"error": "attempt limit reached after interruption"},
            {"attempts": [{"error": "the task ownership was transferred during verification"}]},
            {"attempts": [{"error": "verification exited with status 1", "check_exit_code": 1}]},
            {"attempts": [{"error": "verification exited with status 1", "check_exit_code": 1}]},
            {"attempts": [{"error": "verification exited with status 1"}]},
            {"error": "private detail"},
            {},
        ]
        for index, fields in enumerate(examples):
            run_store.save({
                "id": f"{index:032x}", "status": "failed", "attempts": [],
                "workspace_id": self.workspace, **fields,
            })
        self.claim()
        with run_store._database() as db:
            before = db.execute("SELECT payload FROM workflow_runs ORDER BY id").fetchall()
        view = developer.queue_view()
        self.assertEqual(view["counts"], {"failed": 8, "queued": 1})
        self.assertEqual(view["failure_counts"], {
            "resource_impossible": 1, "interruption_limit": 1,
            "ownership_lost": 1, "verification_failed": 2, "unknown": 3,
        })
        self.assertNotIn("private detail", json.dumps(view))
        with run_store._database() as db:
            after = db.execute("SELECT payload FROM workflow_runs ORDER BY id").fetchall()
        self.assertEqual(before, after)

    def test_queue_view_classifies_only_last_attempt_of_failed_runs(self):
        cases = [
            ("verification exited with status 1", "verification_failed"),
            ("the worker pids budget would exceed the broker total", "resource_pids"),
            ("the worker memory budget would exceed the broker total", "resource_memory"),
            ("the worker CPU budget would exceed the broker total", "resource_cpu"),
            ("resource_impossible: hard limit", "resource_impossible"),
            ("git apply failed: error: corrupt patch at line 7", "patch_corrupt"),
            ("git apply failed: error: patch failed: x:1\nerror: x: patch does not apply", "patch_conflict"),
            ("git fetch failed: fatal: detected dubious ownership in repository", "git_ownership"),
            ("input MCP_LAB_BROKER_SOCKET escapes the execution root", "input_scope"),
            ("the worker checkout does not belong to the registered workspace", "workspace_mismatch"),
            ("unknown private /path RAW_SECRET_TOKEN", "unknown"),
            (None, "unknown"),
        ]
        expected = {}
        for index, (error, category) in enumerate(cases, 1):
            attempt = {"id": "b" * 32}
            if error is not None:
                attempt["error"] = error
            if category == "verification_failed":
                attempt["check_exit_code"] = 1
            run_store.save({
                "id": f"{index:032x}", "status": "failed",
                "attempts": [{"id": "a" * 32, "error": "unrelated earlier failure"}, attempt],
            })
            expected[category] = expected.get(category, 0) + 1
        run_store.save({
            "id": "f" * 32, "status": "verified",
            "attempts": [{"id": "c" * 32, "error": "verification exited with status 1"}],
        })
        view = developer.queue_view()
        self.assertEqual(view["counts"]["failed"], len(cases))
        self.assertEqual(view["counts"]["verified"], 1)
        self.assertEqual(view["failure_counts"], expected)
        self.assertNotIn("RAW_SECRET_TOKEN", json.dumps(view))

    def test_queue_view_uses_one_snapshot_before_host_probe(self):
        prior = self.claim()["run_id"]
        other = {"id": "c" * 32, "workspace_id": self.workspace, "status": "verified", "attempts": []}

        def save_run_then_fail(_state_dir):
            run_store.save(other)
            raise OSError("host probe unavailable")

        with patch("mcp_lab.developer.report", side_effect=save_run_then_fail):
            view = developer.queue_view()

        self.assertEqual(view["counts"], {"queued": 1})
        self.assertEqual([row["id"] for row in view["recent_runs"]], [prior])
        self.assertEqual(run_store.recent_runs(1)[0]["id"], other["id"])

    def test_scoped_queue_rejects_duplicate_cursor_fields(self):
        import base64

        head = self.git("rev-parse", "HEAD")
        for index in (1, 2):
            run_store.save({
                "id": f"{index:032x}", "workspace_id": self.workspace,
                "status": "verified", "base_commit": head,
                "beads_task": f"test-{index}",
                "attempts": [{"verified_tree": f"{index:040x}"}],
            })
        for view in ("candidates", "unfinished"):
            page = developer.queue_view(self.workspace, view=view, limit=1)
            token = page["next_cursor"]
            self.assertIsNotNone(token)
            raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()
            self.assertIsNotNone(developer.queue_view(self.workspace, token, view=view))
            for duplicate in ('"workspace_id":"other"', '"head_sha":"other"',
                              '"sequence":999999', '"off\\u0073et":0'):
                with self.subTest(view=view, duplicate=duplicate):
                    ambiguous = ("{" + duplicate + "," + raw[1:]).encode()
                    encoded = base64.urlsafe_b64encode(ambiguous).decode().rstrip("=")
                    with self.assertRaisesRegex(ValueError, "queue cursor does not match"):
                        developer.queue_view(self.workspace, encoded, view=view)

    def test_scoped_queue_rechecks_head_before_accepting_cursor(self):
        head = self.git("rev-parse", "HEAD")
        for index in (1, 2, 3, 4):
            run_store.save({
                "id": f"{index:032x}", "workspace_id": self.workspace,
                "status": "verified" if index <= 2 else "failed", "base_commit": head,
                "beads_task": f"test-{index}",
                "attempts": [{"verified_tree": f"{index:040x}"}],
            })
        views = ("candidates", "unfinished")
        first = {view: developer.queue_view(self.workspace, limit=1, view=view) for view in views}
        for page in first.values():
            self.assertEqual(page["head_sha"], head)
            self.assertIsNotNone(page["next_cursor"])
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test",
                 "commit", "-qm", "move HEAD", "--allow-empty")
        moved = self.git("rev-parse", "HEAD")
        self.assertNotEqual(head, moved)
        for view in views:
            with self.subTest(view=view):
                with self.assertRaisesRegex(ValueError, "queue cursor does not match this workspace and HEAD"):
                    developer.queue_view(self.workspace, first[view]["next_cursor"], view=view)
                fresh = developer.queue_view(self.workspace, limit=1, view=view)
                self.assertEqual(fresh["head_sha"], moved)
                rows = fresh["candidates" if view == "candidates" else "runs"]
                self.assertTrue(rows)
                self.assertTrue(all(item["stale_base"] for item in rows))

    def test_unfinished_queue_binds_cursor_and_filters_closed_and_foreign_work(self):
        def save(index, **extra):
            run_store.save({
                "id": f"{index:032x}", "workspace_id": self.workspace,
                "status": "failed", "base_commit": "a" * 40, "beads_task": f"test-{index}",
                "attempts": [], "beads_attempt": "private-token", "checkpoint": {
                    "revision": 3, "next_step": "private-step", "sha256": "a" * 64,
                }, **extra,
            })

        save(1)
        save(2, status="interrupted")
        save(3, workspace_id="other")
        save(4, status="cancelled")
        save(5, status="verified", beads_outcome={"status": "closed"})
        first = developer.queue_view(self.workspace, view="unfinished", limit=1)
        self.assertNotIn("private-", json.dumps(first))
        row, = first["runs"]
        self.assertEqual(row["task_id"], "test-2")
        self.assertTrue(row["stale_base"] and row["has_draft"])
        cursor = first["next_cursor"]
        with self.assertRaisesRegex(ValueError, "cursor"):
            developer.queue_view(self.workspace, cursor)
        second = developer.queue_view(self.workspace, cursor, view="unfinished")
        self.assertEqual([r["task_id"] for r in second["runs"]], ["test-1"])
        self.assertIsNone(second["next_cursor"])
        save(1)
        with self.assertRaisesRegex(ValueError, "restart paging"):
            developer.queue_view(self.workspace, cursor, view="unfinished")

    def test_unfinished_queue_uses_latest_event_and_all_scoped_activity_for_cursor(self):
        def save(index, **extra):
            run_id = f"{index:032x}"
            run_store.save({
                "id": run_id, "workspace_id": self.workspace, "status": "failed",
                "attempts": [], "beads_task": f"test-{index}",
                **extra,
            })
            return run_id

        first_id = save(1)
        second_id = save(2)
        save(1, checkpoint={"revision": 7, "saved_at": "fixture-time", "sha256": "a" * 64})
        legacy = save(3)
        closed = save(4, beads_outcome={"status": "closed"})
        foreign = save(5, workspace_id="other")
        with run_store._database() as db:
            db.execute("DELETE FROM workflow_events WHERE run_id=?", (legacy,))
            db.execute("UPDATE workflow_events SET sequence=9000 WHERE run_id=?", (closed,))
            db.execute("UPDATE workflow_events SET sequence=9001 WHERE run_id=?", (foreign,))

        sequence, rows = run_store.unfinished_page(self.workspace, None, 0, 10)
        self.assertEqual(sequence, 9000)
        self.assertEqual([row["id"] for row in rows], [first_id, second_id])
        self.assertEqual(run_store.unfinished_page("empty", 0, 0, 10), (0, []))

        first = developer.queue_view(self.workspace, view="unfinished", limit=1)
        item, = first["runs"]
        self.assertEqual((item["run_id"], item["revision"], item["saved_at"], item["has_draft"]),
                         (first_id, 7, "fixture-time", True))
        cursor = first["next_cursor"]
        self.assertIsNotNone(cursor)
        save(5, workspace_id="other")
        second = developer.queue_view(self.workspace, cursor, view="unfinished", limit=1)
        self.assertEqual([row["run_id"] for row in second["runs"]], [second_id])
        self.assertIsNone(second["next_cursor"])

        save(4, beads_outcome={"status": "closed"})
        with self.assertRaisesRegex(ValueError, "queue changed since the cursor was issued; restart paging"):
            developer.queue_view(self.workspace, cursor, view="unfinished", limit=1)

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
        # Non-candidate events in this workspace do not change the inventory.
        save(7, "e", status="failed")
        save(8, "f", status="queued")
        save(6, "d", "approved", workspace="foreign")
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
        fresh_cursor = developer.queue_view(self.workspace, limit=1)["next_cursor"]
        self.assertIsNotNone(fresh_cursor)
        save(4, "c", status="failed")
        with self.assertRaisesRegex(ValueError, "restart paging"):
            developer.queue_view(self.workspace, fresh_cursor)

    def test_candidate_cursor_survives_old_scoped_activity_and_rejects_a_new_former_candidate_event(self):
        head = self.git("rev-parse", "HEAD")

        def save(index, status="verified", workspace=None):
            run_id = f"{index:032x}"
            run_store.save({
                "id": run_id, "workspace_id": workspace or self.workspace, "status": status,
                "base_commit": head, "attempts": [{"verified_tree": f"{index:040x}"}],
            })
            return run_id

        first_id = save(1)
        former = save(3)
        save(3, "failed")
        second_id = save(2)
        foreign = save(4, workspace="foreign")
        never = save(5, "failed")

        # The newest scoped event belongs to a verified legacy row without a verified event.
        with run_store._database() as db:
            db.execute("UPDATE workflow_events SET status='running' WHERE run_id=?", (second_id,))
            legacy_sequence = db.execute(
                "SELECT sequence FROM workflow_events WHERE run_id=?", (second_id,),
            ).fetchone()[0]
        self.assertEqual(run_store.candidate_page(self.workspace, None, 0, 1)[0], legacy_sequence)
        first = developer.queue_view(self.workspace, limit=1)
        self.assertEqual([row["run_id"] for row in first["candidates"]], [first_id])
        cursor = first["next_cursor"]
        self.assertIsNotNone(cursor)

        # Move the recent slice beyond all relevant events, with a gap in its IDs.
        # The fallback must not scan the foreign workspace's verification history.
        with run_store._database() as db:
            db.execute("BEGIN")
            db.execute("INSERT INTO workflow_events(sequence, run_id, status) VALUES (4096, ?, 'verified')",
                       (foreign,))
            db.executemany("INSERT INTO workflow_events(run_id, status) VALUES (?, 'verified')",
                           [(foreign,)] * 8192)
            db.executemany("INSERT INTO workflow_events(run_id, status) VALUES (?, ?)",
                           [(foreign, "verified"), (never, "failed")] * 128)
            db.commit()

        # Statistics can change SQLite's choice of index. Qualify both plans
        # under the same budget using fresh connections (no accumulated VM work).
        for analyzed in (False, True):
            with self.subTest(analyzed=analyzed), run_store._database() as db:
                if analyzed:
                    db.execute("ANALYZE")
                    db.commit()
                db.execute("PRAGMA query_only = ON")
                # Bound VM instructions rather than timing the query.
                db.set_progress_handler(lambda: 1, 16000)
                with patch.object(run_store, "_database", return_value=nullcontext(db)):
                    second = developer.queue_view(self.workspace, cursor, limit=1)
                self.assertEqual([row["run_id"] for row in second["candidates"]], [second_id])
                self.assertIsNone(second["next_cursor"])

        save(3, "failed")  # Historically verified, even though not visible as a candidate.
        with run_store._database() as db:
            db.execute("BEGIN")
            db.executemany("INSERT INTO workflow_events(run_id, status) VALUES (?, 'verified')",
                           [(foreign,)] * 129)
            db.commit()
        with self.assertRaisesRegex(ValueError, "queue changed since the cursor was issued; restart paging"):
            developer.queue_view(self.workspace, cursor, limit=1)
        latest, _ = run_store.candidate_page(self.workspace, None, 0, 1)
        with run_store._database() as db:
            self.assertEqual(latest, db.execute(
                "SELECT MAX(sequence) FROM workflow_events WHERE run_id=?", (former,),
            ).fetchone()[0])
        self.assertEqual(run_store.candidate_page("empty", 0, 0, 1), (0, []))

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
            ("MCP_LAB_CHECK_NO_SUCCESSFUL_TESTS", "no successful tests"),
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

    def test_check_excerpt_refuses_special_files_and_links(self):
        import os

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / "outside.txt"
            outside.write_text("SECRET")
            stderr = root / "check.stderr.txt"
            stdout = root / "check.stdout.txt"
            stderr.symlink_to(outside)
            os.mkfifo(stdout)
            run = {"attempts": [{"directory": temporary, "check_exit_code": 0}]}
            self.assertEqual(developer._check_excerpt("a" * 32, run), "")
            stdout.unlink()
            os.link(outside, stdout)
            self.assertEqual(developer._check_excerpt("a" * 32, run), "")
            run["attempts"][0]["check_exit_code"] = 1
            self.assertEqual(developer._check_excerpt("a" * 32, run),
                             "Check failed (exit code 1).")

    def test_check_excerpt_known_signal_does_not_open_logs(self):
        with patch.object(developer, "_read_check_log") as read_log:
            for code, expected in ((124, "execution timeout"), (137, "process killed")):
                summary = developer._check_excerpt("a" * 32, {
                    "attempts": [{"directory": "/unused", "check_exit_code": code}],
                })
                self.assertIn(expected, summary)
            read_log.assert_not_called()

    def test_check_excerpt_success_preserves_utf8_and_newlines_with_bound(self):
        with tempfile.TemporaryDirectory() as temporary:
            text = "😀\r\n" + "я" * 1000
            (Path(temporary) / "check.stdout.txt").write_bytes(text.encode("utf-8"))
            result = developer._check_excerpt("a" * 32, {
                "attempts": [{"directory": temporary, "check_exit_code": 0}],
            })
            self.assertEqual(result, text.replace("\r\n", "\n")[:developer.MAX_EXCERPT_CHARS])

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
