import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import self_update as update


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.ops = update.Updater(self.root, self.root / "journal")
        self.base = {"sha": "a"*40, "image": "sha256:"+"1"*64}
        self.target = "b"*64
        self.image = "sha256:"+"2"*64
        for method, result in (("current", self.base), ("revision", self.target),
                               ("build", self.image), ("deploy", None), ("checkout", "c"*40)):
            mock = patch.object(self.ops, method, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)

    def test_require_exact_green_github_revision(self):
        rows = [{"name": name, "app": {"id": 15368}, "head_sha": self.target, "conclusion": "success"}
                for name in ("MCP Core and upstream contracts", "Gitleaks")]
        with patch.dict(os.environ, {"MCP_LAB_UPDATE_REPOSITORY": "example/lab"}), patch.object(
            self.ops, "run", side_effect=lambda *args: json.dumps(dict(total_count=2, check_runs=rows)),
        ):
            self.ops.check_main(self.target)
            rows[1]["conclusion"] = "failure"
            with self.assertRaises(ValueError):
                self.ops.check_main(self.target)

    def test_disconnect_resume_and_rollback(self):
        plan = self.ops.preview("local")
        request = dict(action="apply", source="local", plan_id=plan["plan_id"], confirmed=True)
        self.ops.current.side_effect = [self.base, self.base, {"sha": self.target, "image": self.image}]
        def disconnected(data):
            raise BrokenPipeError()
        self.ops.handle(request, disconnected)
        self.ops.deploy.assert_called_once()
        self.assertEqual(self.ops.history()[0]["status"], "updated")
        self.ops.current.side_effect = None
        self.ops.current.return_value = {"sha": self.target, "image": self.image}
        with self.assertRaises(ValueError):
            self.ops.handle(request, print)
        back = self.ops.preview("rollback")
        self.assertEqual(back["target_sha"], self.base["sha"])
        self.ops.current.side_effect = [self.ops.current.return_value, self.ops.current.return_value, self.base]
        self.ops.handle(dict(request, action="rollback", source="rollback", plan_id=back["plan_id"]), lambda _: None)
        self.assertEqual(self.ops.build.call_count, 1)
        self.assertEqual(self.ops.history()[0]["status"], "rolled_back")

    def test_stale_denied_and_invalid(self):
        plan = self.ops.preview("github")
        request = dict(action="apply", source="github", plan_id=plan["plan_id"], confirmed=True)
        for override in ({"confirmed": "true"}, {"source": "local"}, {"action": "rollback"},
                         {"source": "https://foreign"}, {"plan_id": "invalid"}):
            with self.assertRaises(ValueError):
                self.ops.handle({**request, **override}, print)
        self.ops.revision.return_value = "d"*40
        with self.assertRaises(ValueError):
            self.ops.handle(request, print)
        self.ops.deploy.assert_not_called()

    def test_failed_build_is_durable(self):
        self.ops.build.side_effect = RuntimeError("private diagnostic")
        self.ops.handle(dict(action="apply", source="github", confirmed=True,
                             plan_id=self.ops.preview("github")["plan_id"]), lambda _: None)
        self.assertEqual(self.ops.history()[0]["status"], "failed")
        self.assertNotIn("private diagnostic", str(self.ops.history()))
        self.ops.deploy.assert_not_called()

    def test_real_local_git_and_isolated_build_input(self):
        import subprocess
        from mcp_lab.state import register_workspace
        source = self.root / "source"
        source.mkdir()
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=source, text=True).strip()
        git("init", "-q")
        git("-c", "user.name=Fixture", "-c", "user.email=test@example.test",
            "commit", "-qm", "base", "--allow-empty")
        ws = register_workspace("source", source)
        real = update.Updater(self.root, self.root / "separate")
        run = real.run
        def docker(*argv, **kwargs):
            if argv[0] == "docker":
                self.assertNotEqual(kwargs["cwd"], source)
                Path(argv[3]).write_text(self.image)
                return ""
            return run(*argv, **kwargs)
        with patch.dict(os.environ, {"MCP_LAB_UPDATE_LOCAL_ID": ws.id}), patch.object(real, "run", docker):
            sha = real.revision("local")
            self.assertEqual(sha, git("rev-parse", "HEAD"))
            self.assertEqual(real.build(dict(source="local", target_sha=sha)), self.image)
            (source / "dirty").touch()
            with self.assertRaises(ValueError):
                real.revision("local")
            self.assertEqual(git("rev-parse", "HEAD"), sha)


class OperatorSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_configured_owner_and_explicit_confirmation(self):
        import asyncio
        from mcp import Client
        from mcp_lab.server import create_server
        requests = []
        async def service(reader, writer):
            requests.append(json.loads(await reader.readline()))
            writer.write(b'{"ok":true,"status":"started"}\n')
            await writer.drain()
            writer.close()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "MCP_LAB_STATE_DIR": tmp, "MCP_LAB_UPDATE_SOCKET": "",
        }):
            async with Client(create_server()) as client:
                self.assertTrue((await client.call_tool("lab_update_status", {})).is_error)
            path = str(Path(tmp) / "owner.sock")
            os.environ["MCP_LAB_UPDATE_SOCKET"] = path
            async with await asyncio.start_unix_server(service, path=path):
                for profile in ({"read_only": True}, {"project_management": True}):
                    async with Client(create_server(**profile)) as client:
                        self.assertTrue((await client.call_tool("lab_update_history", {})).is_error)
                async with Client(create_server()) as client:
                    fields = {"source": "local", "plan_id": "a"*64}
                    for consent in (False, "true", 1):
                        self.assertTrue((await client.call_tool("lab_update_apply", {
                            **fields, "confirmed": consent,
                        })).is_error)
                    self.assertFalse(requests)
                    response = await client.call_tool("lab_update_apply", {**fields, "confirmed": True})
                    self.assertFalse(response.is_error, response.content)
                    self.assertEqual(requests, [{**fields, "action": "apply", "confirmed": True}])
