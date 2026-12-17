"""End-to-end integration through MCP + native Beads + SQLite.

Unlike the FakeBeads unit tests, this drives the real pinned ``bd``
binary, the real SQLite run store and the real MCP tool surface: native
tasks are created, searched and linked; a task is claimed through
``dev_claim``, a content patch is verified through ``dev_submit_patch``,
the lease is renewed through ``dev_heartbeat``, the exact tree is reviewed
and previewed, and the task is CAS-closed through ``dev_complete``.

Skipped unless ``MCP_LAB_TEST_BEADS_BIN`` points to the pinned ``bd``
executable (installed on the test-host verification host), so the default
suite never depends on the native binary.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BD = os.environ.get("MCP_LAB_TEST_BEADS_BIN", "")

PATCH = """diff --git a/value.txt b/value.txt
--- a/value.txt
+++ b/value.txt
@@ -1 +1 @@
-before
+after
"""


@unittest.skipUnless(
    BD and Path(BD).is_file(),
    "set MCP_LAB_TEST_BEADS_BIN to the pinned bd executable to run this integration test",
)
class RealBeadsIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_dev_tools_drive_a_native_beads_task_end_to_end(self):
        from mcp import Client
        from mcp_lab import beads
        from mcp_lab.projects import attach_project

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        catalog = root / "projects"
        catalog.mkdir()
        repository = "example-org/integration-fixture"
        environment = patch.dict(os.environ, {
            "MCP_LAB_STATE_DIR": str(root / "state"),
            "MCP_LAB_ROOT": str(root),
            "MCP_LAB_PROJECTS_ROOT": str(catalog),
            "MCP_LAB_REVIEWER": "/usr/local/bin/mcp-lab-reviewer",
            "MCP_LAB_TEST_PROFILES_JSON": json.dumps({
                "python-tests": {
                    "worker_image": "fixture",
                    "check": ["/usr/local/bin/python", "-m", "pytest"],
                },
            }),
            "MCP_LAB_DEFAULT_TEST_PROFILE": "python-tests",

        })
        environment.start()
        self.addCleanup(environment.stop)
        home = root / "home"
        home.mkdir()
        repo = catalog / "integration-fixture"
        repo.mkdir()
        git_env = {
            "HOME": str(home),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "CI": "true",
            "BD_DISABLE_METRICS": "1",
            "PATH": os.defpath,
        }

        beads_dir: Path | None = None

        def bd(*arguments: str, cwd: Path = repo) -> str:
            environment = dict(git_env)
            if beads_dir is not None:
                environment["BEADS_DIR"] = str(beads_dir)
            return subprocess.run(
                [BD, *arguments], cwd=str(cwd), env=environment,
                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=120, check=True,
            ).stdout.strip()

        subprocess.run(
            ["git", "init", "-q"], cwd=str(repo), check=True,
            env={**git_env, "HOME": str(home)}, timeout=30,
        )
        for key, value in (("user.name", "Test"), ("user.email", "test@example.test")):
            subprocess.run(
                ["git", "-c", f"{key}={value}", "config", key, value],
                cwd=str(repo), check=True, env=git_env, timeout=30,
            )
        (repo / "value.txt").write_text("before\n")
        subprocess.run(["git", "add", "value.txt"], cwd=str(repo), check=True,
                       env=git_env, timeout=30)
        subprocess.run(
            ["git", "commit", "-qm", "base"], cwd=str(repo), check=True,
            env=git_env, timeout=30,
        )
        subprocess.run(
            ["git", "remote", "add", "origin", f"https://github.com/{repository}.git"],
            cwd=str(repo), check=True, env=git_env, timeout=30,
        )
        project = attach_project(
            "integration-fixture", path=repo, repository=repository, remote="origin",
        )
        workspace_id = project.workspace_id
        beads_dir = root / "state" / "beads" / workspace_id

        installer = patch(
            "mcp_lab.artifacts.component_install_status", return_value=Path(BD),
        )
        installer.start()
        self.addCleanup(installer.stop)

        def unwrap(result):
            data = result.structured_content or {}
            return data.get("result", data) if isinstance(data, dict) else data

        from mcp_lab.server import create_server

        async with Client(create_server()) as client:
            uninitialized = await client.call_tool("dev_tasks", {
                "workspace_id": workspace_id,
            })
            self.assertTrue(uninitialized.is_error)
            self.assertFalse(beads_dir.exists())

            agent_task = unwrap(await client.call_tool("dev_task_create", {
                "workspace_id": workspace_id,
                "title": "Autonomous task creation fixture",
                "description": "Exercise deterministic Beads task creation through MCP.",
                "idempotency_key": "integration-autonomy-001",
                "priority": 2,
                "issue_type": "task",
            }))
            self.assertFalse((repo / ".beads").exists())
            self.assertTrue((beads_dir / "embeddeddolt").is_dir())
            self.assertTrue((beads_dir / "config.yaml").is_file())
            task_id = bd("create", "Integration fixture", "-p", "1", "--silent")
            self.assertRegex(task_id, r"^[A-Za-z0-9-]+$")

            retried_task = unwrap(await client.call_tool("dev_task_create", {
                "workspace_id": workspace_id,
                "title": "Autonomous task creation fixture",
                "description": "Exercise deterministic Beads task creation through MCP.",
                "idempotency_key": "integration-autonomy-001",
                "priority": 2,
                "issue_type": "task",
            }))
            self.assertTrue(agent_task["created"])
            self.assertFalse(retried_task["created"])
            agent_task_id = agent_task["task"]["id"]
            self.assertEqual(agent_task_id, retried_task["task"]["id"])

            # An ordinary (run-less) task closes through dev_task_complete.
            throwaway = bd("create", "Throwaway close fixture", "-p", "2", "--silent")
            closed = unwrap(await client.call_tool("dev_task_complete", {
                "workspace_id": workspace_id, "task_id": throwaway,
                "reason": "integration close evidence",
                "expected_status": "open", "expected_assignee": "",
            }))
            self.assertTrue(closed["changed"], closed)
            shown_throwaway = json.loads(bd("show", throwaway, "--json", "--brief-deps"))[0]
            self.assertEqual(shown_throwaway["status"], "closed")
            self.assertIn("integration close evidence", shown_throwaway.get("notes", ""))
            # CAS guard: a second close with stale expectations is refused.
            again = await client.call_tool("dev_task_complete", {
                "workspace_id": workspace_id, "task_id": throwaway,
                "reason": "second", "expected_status": "open", "expected_assignee": "",
            })
            self.assertTrue(again.is_error)

            matches = unwrap(await client.call_tool("dev_task_search", {
                "workspace_id": workspace_id, "query": "autonomous task creation", "limit": 10,
            }))
            self.assertIn(agent_task_id, {item["id"] for item in matches})

            updated_task = unwrap(await client.call_tool("dev_task_update", {
                "workspace_id": workspace_id, "task_id": agent_task_id,
                "expected_status": "open", "expected_assignee": "", "priority": 3,
            }))
            self.assertEqual(updated_task["task"]["priority"], 3)
            context = unwrap(await client.call_tool("dev_context", {
                "target": agent_task_id, "workspace_id": workspace_id,
                "text_field": "description", "text_offset": 0, "text_limit": 10,
            }))
            self.assertEqual(context["text"]["content"], "Exercise d")
            self.assertEqual(context["text"]["next_offset"], 10)
            noted = unwrap(await client.call_tool("dev_task_update", {
                "workspace_id": workspace_id, "task_id": agent_task_id,
                "expected_status": "open", "expected_assignee": "",
                "append_notes": "Native note receipt",
                "expected_notes_sha256": context["task"]["notes_sha256"],
            }))
            self.assertEqual(noted["task"]["notes"], "Native note receipt")
            self.assertEqual(noted["task"]["description_sha256"], context["text"]["sha256"])

            edge = unwrap(await client.call_tool("dev_task_dependency", {
                "workspace_id": workspace_id, "task_id": agent_task_id,
                "depends_on": task_id, "operation": "add", "dependency_type": "blocks",
            }))
            self.assertTrue(edge["changed"])
            for source, direction, target in (
                (agent_task_id, "dependencies", task_id),
                (task_id, "dependents", agent_task_id),
            ):
                view = unwrap(await client.call_tool("dev_context", {
                    "workspace_id": workspace_id, "target": source,
                }))
                self.assertIn(target, [row["id"] for row in view["task"][direction]])
            duplicate_edge = unwrap(await client.call_tool("dev_task_dependency", {
                "workspace_id": workspace_id, "task_id": agent_task_id,
                "depends_on": task_id, "operation": "add", "dependency_type": "blocks",
            }))
            self.assertFalse(duplicate_edge["changed"])
            selected = {"workspace_id": workspace_id, "task_id": agent_task_id}
            manual = await client.call_tool("dev_task_update", {
                **selected, "expected_status": "open", "expected_assignee": "", "status": "in_progress",
            })
            self.assertTrue(manual.is_error)
            self.assertIn("dev_claim", manual.content[0].text)
            # Native --claim by itself accepts an open task with a live blocker.
            blocked = await client.call_tool("dev_claim", selected)
            self.assertTrue(blocked.is_error)
            self.assertIn("not ready", blocked.content[0].text)
            self.assertIsNone(beads.owner_of(root, workspace_id, agent_task_id))
            removed_edge = unwrap(await client.call_tool("dev_task_dependency", {
                "workspace_id": workspace_id, "task_id": agent_task_id,
                "depends_on": task_id, "operation": "remove", "dependency_type": "blocks",
            }))
            self.assertTrue(removed_edge["changed"])

            listed = unwrap(await client.call_tool(
                "dev_tasks", {"workspace_id": workspace_id},
            ))
            self.assertIn(task_id, {item["id"] for item in listed})

            # Hand off an unsubmitted draft between two independent chats.
            one, two = [unwrap(await client.call_tool("dev_session_open", {}))["session_token"]
                        for _ in range(2)]
            task = {"task_id": agent_task_id, "workspace_id": workspace_id,
                    "profile_id": "python-tests", "project_id": project.id}
            invalid = await client.call_tool("dev_claim", {
                **task, "session_token": one, "spec_change": "invalid/name",
            })
            self.assertTrue(invalid.is_error)
            failed = unwrap(await client.call_tool("dev_context", {
                "workspace_id": workspace_id, "target": agent_task_id,
            }))
            self.assertEqual(failed["task"]["status"], "open")
            self.assertFalse(failed["task"].get("assignee"))
            self.assertIsNone(failed["run"])
            owner = unwrap(await client.call_tool("dev_claim", {**task, "session_token": one}))
            self.assertEqual(owner["handoff"]["tool"], "dev_submit_patch")
            auth = {"run_id": owner["run_id"], "attempt_id": owner["attempt_id"], "session_token": one}
            empty_resume = await client.call_tool("dev_resume", auth)
            self.assertTrue(empty_resume.is_error)
            self.assertIn("dev_submit_patch", empty_resume.content[0].text)
            claimed_state = {**selected, "expected_status": "in_progress", "expected_assignee": owner["agent_id"]}
            self.assertTrue((await client.call_tool("dev_task_update", {
                **claimed_state, "session_token": two, "status": "open",
            })).is_error)
            self.assertTrue((await client.call_tool("dev_task_complete", {
                **claimed_state, "session_token": one, "reason": "No verified evidence",
            })).is_error)
            saved = unwrap(await client.call_tool("dev_handoff", {
                **auth, "action": "save", "progress": "Draft only", "next_step": "Run tests", "patch": PATCH,
            }))
            task_args = {"target": agent_task_id, "workspace_id": workspace_id}
            task_view = unwrap(await client.call_tool("dev_context", {**task_args, "session_token": two}))["task"]
            evidence = "Helper evidence: checked the task scope independently"
            note = {
                "task_id": agent_task_id, "workspace_id": workspace_id, "session_token": two,
                "append_notes": evidence, "expected_notes_sha256": task_view["notes_sha256"],
                "expected_status": task_view["status"], "expected_assignee": task_view["assignee"],
            }
            added = unwrap(await client.call_tool("dev_task_update", note))
            self.assertTrue(added["changed"])
            self.assertEqual(added["task"]["status"], task_view["status"])
            self.assertEqual(added["task"]["assignee"], owner["agent_id"])
            self.assertTrue((await client.call_tool("dev_task_update", note)).is_error)
            owner_view = unwrap(await client.call_tool("dev_context", {**task_args, "session_token": one}))
            self.assertEqual(owner_view["task"]["notes"], "Native note receipt\n" + evidence)

            busy = unwrap(await client.call_tool("dev_claim", {**task, "session_token": two}))
            self.assertEqual(busy["status"], "claimed_by_agent")
            self.assertTrue(busy["lease_expires_at"])
            self.assertNotIn("checkpoint", busy)
            queue = unwrap(await client.call_tool("dev_queue", {
                "workspace_id": workspace_id, "view": "unfinished",
            }))
            orientation = unwrap(await client.call_tool("dev_workspace_context", {"workspace_id": workspace_id}))
            self.assertEqual(orientation["unfinished"]["runs"], queue["runs"])
            self.assertEqual(queue["runs"][0]["run_id"], owner["run_id"])
            self.assertNotIn("Draft only", str(queue))
            self.assertNotIn(owner["attempt_id"], str(queue))
            self.assertTrue((await client.call_tool("dev_handoff", {
                **auth, "session_token": two, "action": "read",
            })).is_error)
            released = unwrap(await client.call_tool("dev_handoff", {
                **auth, "action": "release", "confirmed": True, "expected_revision": saved["revision"],
            }))
            self.assertTrue(released["released"])
            self.assertIsNone(beads.owner_of(root, workspace_id, agent_task_id))
            resumed = unwrap(await client.call_tool("dev_claim", {**task, "session_token": two}))
            self.assertEqual(resumed["run_id"], owner["run_id"])
            self.assertNotEqual(resumed["attempt_id"], owner["attempt_id"])
            self.assertEqual(resumed["checkpoint"]["next_step"], "Run tests")
            self.assertEqual(base64.b64decode(resumed["checkpoint"]["draft"]["data"]), PATCH.encode())
            self.assertTrue((await client.call_tool("dev_handoff", {**auth, "action": "read"})).is_error)
            draft = unwrap(await client.call_tool("dev_handoff", {
                **auth, "session_token": two, "attempt_id": resumed["attempt_id"], "action": "read",
            }))
            self.assertEqual(base64.b64decode(draft["draft"]["data"]), PATCH.encode())

            bd("update", task_id, "--append-notes", "Prior engineering evidence", "--json")
            claimed = unwrap(await client.call_tool("dev_claim", {
                "task_id": task_id, "workspace_id": workspace_id,
                "profile_id": "python-tests", "project_id": project.id,
            }))
            self.assertEqual(claimed["status"], "claimed", claimed)
            run_id, token = claimed["run_id"], claimed["attempt_id"]
            self.assertRegex(token, r"[0-9a-f]{32}")

            # The native ownership is live on the real task.
            self.assertEqual(
                beads.owner_of(root, workspace_id, task_id),
                beads_service_principal(),
            )

            with patch("mcp_lab.orchestrator._launch", return_value=SimpleNamespace(
                stdout="checked\n", stderr="", returncode=0,
            )):
                submitted = unwrap(await client.call_tool("dev_submit_patch", {
                    "run_id": run_id, "attempt_id": token,
                    "patch": PATCH,
                }))
            self.assertEqual(submitted["status"], "verified", submitted)
            task_ref = {"target": task_id, "workspace_id": workspace_id}
            bead_view = unwrap(await client.call_tool("dev_context", task_ref))
            self.assertEqual(bead_view["task"]["status"], "in_progress")
            self.assertEqual(bead_view["run"]["id"], run_id)
            self.assertEqual(bead_view["handoff"]["stage"], "needs_review")
            self.assertEqual(bead_view["handoff"]["tool"], "dev_review")
            self.assertNotIn(token, repr(bead_view))
            search = unwrap(await client.call_tool("dev_task_search", {
                "workspace_id": workspace_id, "query": task_id, "brief": True,
            }))
            self.assertEqual([(row["id"], row["run"]) for row in search], [
                (task_id, {"id": run_id, "status": "verified"}),
            ])
            async with Client(create_server(read_only=True)) as observer:
                limited = unwrap(await observer.call_tool("dev_context", task_ref))["handoff"]
                self.assertEqual(limited["stage"], "needs_review")
                self.assertEqual(limited["tool"], "dev_results")
            automatic = unwrap(await client.call_tool("dev_handoff", {
                "run_id": run_id, "attempt_id": token, "action": "read",
            }))
            self.assertEqual(base64.b64decode(automatic["draft"]["data"]), PATCH.encode())

            renewed = unwrap(await client.call_tool("dev_heartbeat", {
                "run_id": run_id, "attempt_id": token,
            }))
            self.assertTrue(renewed["ownership_current"], renewed)

            release = unwrap(await client.call_tool("dev_handoff", {
                "run_id": run_id, "attempt_id": token, "action": "release",
                "expected_revision": automatic["revision"], "confirmed": True,
            }))
            self.assertTrue(release["released"])
            released_bead = unwrap(await client.call_tool("dev_context", task_ref))
            self.assertEqual(released_bead["task"]["status"], "open")
            self.assertEqual(released_bead["run"]["id"], run_id)
            self.assertEqual(released_bead["handoff"]["tool"], "dev_claim")
            self.assertEqual(released_bead["handoff"]["after_claim"], "dev_review")
            self.assertTrue((await client.call_tool("dev_review", {
                "run_id": run_id, "attempt_id": token,
            })).is_error)
            resumed = unwrap(await client.call_tool("dev_claim", {
                "task_id": task_id, "workspace_id": workspace_id, "profile_id": "python-tests",
            }))
            self.assertEqual(resumed["run_id"], run_id)
            self.assertEqual(resumed["run_status"], "verified")
            self.assertNotEqual(resumed["attempt_id"], token)
            token = resumed["attempt_id"]

            # Rebase the same claimed Bead after unrelated main changes.
            from mcp_lab.orchestrator import get_run, resume_run

            def git(*args):
                return subprocess.check_output(
                    ["git", *args], cwd=repo, env=git_env, text=True, timeout=30,
                ).strip()

            prior = get_run(run_id)
            (repo / "unrelated.txt").write_text("new baseline\n")
            git("add", "unrelated.txt")
            git("commit", "-qm", "advance baseline")
            rebase_auth = {
                "run_id": run_id, "attempt_id": token,
                "expected_base": prior["base_commit"], "expected_head": git("rev-parse", "HEAD"),
                "expected_branch": git("branch", "--show-current"),
                "expected_revision": resumed["checkpoint"]["revision"],
                "expected_candidate_sha256": prior["result_sha256"],
            }
            queued = unwrap(await client.call_tool("dev_rebase", rebase_auth))
            self.assertEqual((queued["run_id"], queued["task_id"], queued["status"]), (run_id, task_id, "queued"))
            self.assertFalse(queued["verified"])
            with patch("mcp_lab.orchestrator._launch", return_value=SimpleNamespace(
                stdout="checked new base\n", stderr="", returncode=0,
            )):
                verified = resume_run(run_id, None, None, recover=True)
            self.assertEqual(verified["status"], "verified")
            self.assertEqual(verified["attempts"][-1]["verified_tree"], queued["proposed_tree"])
            self.assertEqual(verified["attempts"][0]["base_commit"], prior["base_commit"])
            self.assertIsNone(verified.get("review"))
            self.assertEqual(git("status", "--porcelain"), "")

            with patch("mcp_lab.orchestrator._launch", return_value=SimpleNamespace(
                stdout=json.dumps({"decision": "approved", "summary": "independent fixture review"}),
                stderr="", returncode=0,
            )):
                reviewed = unwrap(await client.call_tool("dev_review", {
                    "run_id": run_id, "attempt_id": token,
                }))
            self.assertEqual(reviewed["decision"], "approved", reviewed)
            tree = get_run_tree(run_id)
            approved = unwrap(await client.call_tool("dev_context", task_ref))["handoff"]
            self.assertEqual(approved["stage"], "needs_publication_approval")
            self.assertEqual(approved["tool"], "dev_publish_preview")

            preview = unwrap(await client.call_tool("dev_publish_preview", {
                "run_id": run_id,
            }))
            self.assertEqual(preview["verified_tree"], tree)
            self.assertIn("value.txt", {item["path"] for item in preview["files"]})
            self.assertIn("+after", preview["diff_preview"])

            denied_export = await client.call_tool("dev_publish_export", {
                "run_id": run_id, "attempt_id": token,
            })
            self.assertTrue(denied_export.is_error)
            exported = unwrap(await client.call_tool("dev_publish_export", {
                "run_id": run_id, "attempt_id": token, "confirmed": True,
            }))
            self.assertEqual(exported["verified_tree"], tree)
            self.assertEqual(exported["repository"], repository)
            self.assertEqual(
                next(item["content"] for item in exported["files"] if item["path"] == "value.txt"),
                "after\n",
            )
            publication = unwrap(await client.call_tool("dev_record_publication", {
                "run_id": run_id,
                "attempt_id": token,
                "repository": exported["repository"],
                "base": "main",
                "base_commit": exported["base_commit"],
                "branch": exported["branch_hint"],
                "commit_sha": "a" * 64,
                "tree_sha": exported["verified_tree"],
                "pull_request_url": f"https://github.com/{repository}/pull/999",
                "draft": True,
                "confirmed": True,
            }))
            self.assertTrue(publication["changed"])
            self.assertEqual(publication["delivery"]["tree"], tree)
            delivered = unwrap(await client.call_tool("dev_context", task_ref))["handoff"]
            self.assertEqual(delivered["stage"], "pr_recorded")
            self.assertEqual(delivered["tool"], "dev_results")
            self.assertIn("CI", delivered["external_check"])
            self.assertIsNone(delivered["merged"])

            completed = unwrap(await client.call_tool("dev_complete", {
                "run_id": run_id, "attempt_id": token,
            }))
            self.assertEqual(completed["status"], "verified", completed)
            self.assertEqual(completed["beads_outcome"]["task_id"], task_id)
            closed_view = unwrap(await client.call_tool("dev_context", task_ref))
            self.assertEqual(closed_view["task"]["status"], "closed")
            self.assertEqual(closed_view["run"]["id"], run_id)
            self.assertEqual(closed_view["handoff"]["stage"], "closed")
            self.assertEqual(closed_view["handoff"]["tool"], "dev_results")

            # The real Beads store confirms the CAS close.
            shown = json.loads(bd("show", task_id, "--json", "--brief-deps"))[0]
            self.assertEqual(shown["status"], "closed")
            self.assertEqual(
                shown.get("notes"),
                "Prior engineering evidence\n" + completed["beads_outcome"]["reason"],
            )
            repeated = unwrap(await client.call_tool("dev_complete", {
                "run_id": run_id, "attempt_id": token,
            }))
            self.assertEqual(repeated["beads_outcome"], completed["beads_outcome"])
            self.assertEqual(json.loads(bd("show", task_id, "--json", "--brief-deps"))[0]["notes"], shown["notes"])
            self.assertIsNone(beads.owner_of(root, workspace_id, task_id))

            results = unwrap(await client.call_tool("dev_results", {"run_id": run_id}))
            self.assertEqual(results["status"], "verified")
            self.assertTrue(results["ownership"]["current"])


def beads_service_principal() -> str:
    from mcp_lab import developer

    return developer.server_principal()


def get_run_tree(run_id: str) -> str:
    from mcp_lab.orchestrator import get_run

    return get_run(run_id)["attempts"][-1]["verified_tree"]


if __name__ == "__main__":
    unittest.main()
