from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import Client

from mcp_lab import developer, orchestrator, run_store
from mcp_lab._process import ProcessResult, ProcessRunnerError
from mcp_lab.broker import BrokerError
from mcp_lab.delivery import publish_run
from mcp_lab.server import create_server
from mcp_lab.state import register_workspace

_IMAGE = "sha256:" + "a" * 64
_REVIEWER = "/opt/mcp-lab-review/review"
_PATCH = """diff --git a/value.txt b/value.txt
--- a/value.txt
+++ b/value.txt
@@ -1 +1 @@
-before
+after
"""


class ScopedMCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        state = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(root / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.repo = root / "repo"
        self.repo.mkdir()
        (self.repo / "value.txt").write_text("before\n")
        (self.repo / "link.txt").symlink_to("value.txt")
        (self.repo / "binary").write_bytes(b"\xff")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "base")
        self.workspace = register_workspace("scoped", self.repo)
        check = ["/usr/local/bin/python", "-m", "unittest"]
        self.check = check
        configuration = patch.dict(os.environ, {
            "MCP_LAB_REVIEWER": _REVIEWER,
            "MCP_LAB_BROKER_SOCKET": str(root / "broker.sock"),
            "MCP_LAB_EXECUTION_MODE": "broker",
            "MCP_LAB_DELIVERY_DESTINATIONS": json.dumps({self.workspace.id: ["example/project", "main"]}),
            "MCP_LAB_TEST_PROFILES_JSON": json.dumps({"python-tests": {"worker_image": _IMAGE, "check": check}}),
            "MCP_LAB_DEFAULT_TEST_PROFILE": "python-tests",
        })
        configuration.start()
        self.addCleanup(configuration.stop)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True, timeout=10).strip()

    async def test_source_scope_and_schema(self):
        (self.repo / "value.txt").write_text("dirty\n")
        (self.repo / "untracked.txt").write_text("untracked\n")
        async with Client(create_server()) as client:
            tools = {item.name: item for item in (await client.list_tools()).tools}
            self.assertEqual(set(tools["dev_claim"].input_schema["properties"]), {"task_id", "workspace_id", "profile_id", "agent_id", "spec_change", "project_id", "session_token"})
            self.assertEqual(set(tools["dev_submit_patch"].input_schema["properties"]), {"run_id", "attempt_id", "patch", "session_token"})
            for name in ("dev_claim", "dev_submit_patch"):
                self.assertNotIn("session_token", tools[name].input_schema.get("required", []))
            self.assertTrue({"dev_submit", "workspace_register"}.isdisjoint(tools))
            for selector in (self.workspace.id, self.workspace.name, self.workspace.name.upper()):
                source = await client.call_tool("dev_read_file", {"path": "value.txt", "workspace_id": selector})
                self.assertEqual(source.structured_content["content"], "before\n")
                self.assertEqual(source.structured_content["head_sha"], self.git("rev-parse", "HEAD"))
                self.assertEqual(source.structured_content["workspace_id"], self.workspace.id)
            for path in ("../value.txt", "/etc/passwd", "link.txt", "untracked.txt", "binary", "*"):
                result = await client.call_tool("dev_read_file", {"path": path, "workspace_id": self.workspace.id})
                self.assertTrue(result.is_error, path)
            for name, args in (
                ("dev_read_file", {"path": "value.txt", "workspace_id": "unregistered"}),
                ("dev_read_file", {"path": "value.txt", "workspace_id": self.workspace.id, "revision": "bogus"}),
            ):
                self.assertTrue((await client.call_tool(name, args)).is_error, name)

    async def test_source_read_reports_domain_errors_and_handles_large_text(self):
        content = "é" * 40_000 + "\n"
        data = content.encode("utf-8")
        (self.repo / "large.txt").write_bytes(data)
        self.git("add", "large.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "large fixture")
        head = self.git("rev-parse", "HEAD")

        async with Client(create_server()) as client:
            result = await client.call_tool(
                "dev_read_file", {"workspace_id": self.workspace.id, "path": "large.txt"},
            )
            self.assertFalse(result.is_error, result)
            self.assertEqual(result.structured_content["content"], content)
            self.assertEqual(result.structured_content["file_sha256"], hashlib.sha256(data).hexdigest())

            for arguments, expected in (
                ({"path": "missing.txt"}, ("does not exist",)),
                ({"path": "../value.txt"}, ("inside",)),
                ({"path": "value.txt", "revision": head}, ("head", "worktree")),
            ):
                with self.subTest(arguments=arguments):
                    error = await client.call_tool(
                        "dev_read_file", {"workspace_id": self.workspace.id, **arguments},
                    )
                    self.assertTrue(error.is_error)
                    message = "\n".join(getattr(item, "text", "") for item in error.content)
                    for fragment in expected:
                        self.assertIn(fragment, message)

    async def test_workspace_tools_do_not_expose_git_backend_diagnostics(self):
        diagnostic = "private backend diagnostic marker"
        generic = "check the registered repository and its HEAD"
        failures = (
            (ProcessResult(128, diagnostic, diagnostic), generic),
            (ProcessRunnerError(diagnostic, kind="start"), generic),
            (ProcessRunnerError(diagnostic, kind="timeout"), "Git inspection timed out"),
            (ProcessRunnerError(diagnostic, kind="output_limit"), "output limit"),
            (OSError(diagnostic), generic),
            (RuntimeError(diagnostic), generic),
        )
        workspace = {"workspace_id": self.workspace.id}
        for options, tool, arguments in (
            ({}, "dev_read_file", {**workspace, "path": "value.txt"}),
            ({"read_only": True}, "dev_git_status", workspace),
            ({"project_management": True}, "dev_git_status", workspace),
        ):
            async with Client(create_server(**options)) as client:
                for failure, expected in failures:
                    with self.subTest(options=options, failure=type(failure).__name__, expected=expected):
                        with patch("mcp_lab.workspace_files.run_bounded_process") as runner:
                            if isinstance(failure, Exception):
                                runner.side_effect = failure
                            else:
                                runner.return_value = failure
                            error = await client.call_tool(tool, arguments)
                            runner.assert_called_once()
                        self.assertTrue(error.is_error)
                        message = "\n".join(item.text for item in error.content)
                        self.assertNotIn(diagnostic, message)
                        self.assertIn(expected, message)

    async def test_resource_refusal_explains_the_current_candidate_without_using_old_logs(self):
        diagnostic = "synthetic private broker diagnostic"
        refusal = BrokerError(diagnostic, code="resource_impossible")
        summary = (
            "Verification did not start: the requested resources exceed Broker limits. "
            "Check the approved test profile and Broker limits before retrying."
        )

        async def submit(client, keys, result, candidate=_PATCH):
            with patch("mcp_lab.orchestrator._launch") as launch:
                if isinstance(result, Exception):
                    launch.side_effect = result
                else:
                    launch.return_value = result
                response = await client.call_tool("dev_submit_patch", keys | {"patch": candidate})
                launch.assert_called_once()
            self.assertFalse(response.is_error, "synthetic submission unexpectedly failed")
            self.assertEqual(response.structured_content["status"], "failed")
            return response.structured_content["attempt"]

        async def check_receipt(keys, history):
            run_id = keys["run_id"]
            stored = orchestrator.get_run(run_id)
            before = len(stored["attempts"])
            self.assertEqual(before, history)
            with run_store._database() as db:
                sequence = db.execute("SELECT MAX(sequence) FROM workflow_events").fetchone()[0]
            for profile in ({}, {"read_only": True}, {"project_management": True}):
                async with Client(create_server(**profile)) as client:
                    for tool, params in (
                        ("dev_results", {"run_id": run_id}), ("dev_context", {"target": run_id}),
                    ):
                        with self.subTest(history=history, profile=profile, tool=tool):
                            response = await client.call_tool(tool, params)
                            self.assertFalse(response.is_error)
                            self.assertEqual(response.structured_content["status"], "failed")
                            self.assertNotIn(diagnostic, response.model_dump_json())
                            self.assertNotIn(keys["attempt_id"], response.model_dump_json())
                            self.assertEqual(response.structured_content["check_excerpt"], summary)
                            if tool == "dev_context":
                                self.assertEqual(response.structured_content["handoff"]["tool"], "dev_results")
            with run_store._database() as db:
                self.assertEqual(db.execute("SELECT MAX(sequence) FROM workflow_events").fetchone()[0], sequence)
            self.assertEqual(orchestrator.get_run(run_id), stored)

        principal = developer.server_principal()
        with (
            patch("mcp_lab.beads.claim", return_value={"status": "claimed", "owner": principal}),
            patch("mcp_lab.beads.owned_request", return_value="Change value"),
            patch("mcp_lab.beads.owner_of", return_value=principal),
            patch("mcp_lab.beads.heartbeat", return_value=True),
        ):
            async with Client(create_server()) as client:
                claim = await client.call_tool("dev_claim", {"task_id": "fixture-limits", "workspace_id": self.workspace.id})
                self.assertFalse(claim.is_error)
                keys = {key: claim.structured_content[key] for key in ("run_id", "attempt_id")}
                self.assertIsNone(await submit(client, keys, refusal))
                await check_receipt(keys, 0)
                attempt = await submit(client, keys, ProcessResult(7, "", ""))
                self.assertEqual(attempt["check_exit_code"], 7)
                failure = await client.call_tool("dev_results", {"run_id": keys["run_id"]})
                self.assertEqual(failure.structured_content["check_excerpt"], "Check failed (exit code 7).")
                newer = _PATCH.replace("+after", "+new candidate")
                self.assertIsNone(await submit(client, keys, refusal, newer))
                saved = orchestrator.get_run(keys["run_id"])
                self.assertTrue(saved["pending_input"])
                self.assertEqual(saved["checkpoint"]["sha256"], hashlib.sha256(newer.encode()).hexdigest())
                await check_receipt(keys, 1)
        self.assertEqual((self.repo / "value.txt").read_text(), "before\n")

    async def test_candidate_review_and_publication_guard(self):
        with (
            patch("mcp_lab.developer.beads_service.claim", return_value={
                "status": "claimed", "owner": developer.server_principal(),
            }),
            patch("mcp_lab.developer.beads_service.owned_request", return_value="Change value"),
            patch("mcp_lab.developer.beads_service.owner_of", return_value=developer.server_principal()),
            patch("mcp_lab.orchestrator._wait_for_beads", return_value=False),
            patch.object(orchestrator._LeaseWatchdog, "start"),
            patch.object(orchestrator._LeaseWatchdog, "stop", return_value=False),
            patch("mcp_lab.orchestrator._launch") as launch,
        ):
            launch.side_effect = [
                ProcessResult(0, "tests passed", ""),
                ProcessResult(0, '{"decision":"approved","summary":"independent review"}', ""),
            ]
            async with Client(create_server()) as client:
                claim = await client.call_tool("dev_claim", {"task_id": "fixture-accept", "workspace_id": self.workspace.id})
                self.assertFalse(claim.is_error, claim)
                self.assertEqual(claim.structured_content["handoff"]["tool"], "dev_submit_patch")
                keys = {key: claim.structured_content[key] for key in ("run_id", "attempt_id")}
                invalid = await client.call_tool("dev_submit_patch", keys | {"patch": "я" * (1024 * 1024 + 1)})
                self.assertTrue(invalid.is_error)
                submitted = await client.call_tool("dev_submit_patch", keys | {"patch": _PATCH})
                self.assertFalse(submitted.is_error, submitted)
                self.assertEqual(submitted.structured_content["status"], "verified")
                reviewed = await client.call_tool("dev_review", keys)
                self.assertFalse(reviewed.is_error, reviewed)
                self.assertEqual(reviewed.structured_content["decision"], "approved")
                preview = await client.call_tool("dev_publish_preview", {"run_id": keys["run_id"]})
                self.assertFalse(preview.is_error, preview)
                receipt = preview.structured_content
                self.assertIn("-before\n+after", receipt["diff_preview"])
                self.assertEqual(receipt["verified_tree"], launch.call_args.kwargs["expected_tree"])
                self.assertEqual(launch.call_args.args[0], [_REVIEWER])
                self.assertEqual(launch.call_args_list[0].args[0], self.check)
                self.assertEqual((self.repo / "value.txt").read_text(), "before\n")
                with self.assertRaisesRegex(ValueError, "configured destination"):
                    publish_run(keys["run_id"], "elsewhere/project", "main", True, expected_tree=receipt["verified_tree"])
                with self.assertRaisesRegex(ValueError, "changed"):
                    publish_run(keys["run_id"], "example/project", "main", True, expected_tree="old-tree")
