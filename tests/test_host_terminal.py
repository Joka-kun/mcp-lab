from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import ElicitResult

from mcp_lab import host_terminal as host
from mcp_lab._process import ProcessResult, ProcessRunnerError, run_bounded_process
from mcp_lab.server import create_server
from tests import HermeticStateMixin


PRIVILEGED = {"program": "id", "args": ["-u"], "timeout_seconds": 600}
SUDO_TOOL_ARGS = {"target": "one", "program": "id", "args": ["-u"]}


class HostTerminalTests(HermeticStateMixin, unittest.TestCase):
    def test_account_and_os_are_reported(self):
        result = host.execute({"action": "list"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["home"], str(Path.home()))
        self.assertTrue(result["user"])
        self.assertEqual(result["host"], socket.gethostname())
        self.assertTrue(result["os"])

    def test_runs_in_selected_directory_without_shell_interpretation(self):
        with tempfile.TemporaryDirectory() as directory:
            result = host.execute({"program": "pwd", "cwd": directory})
            self.assertEqual(result["stdout"].strip(), str(Path(directory).resolve()))
            argument = "$(pwd) ; * & | > текст"
            result = host.execute({"program": "printf", "args": ["%s", argument], "cwd": directory})
            self.assertEqual(result["stdout"], argument)
            self.assertTrue(result["ok"])
            self.assertFalse(result["stdout_truncated"])
            self.assertFalse(result["stderr_truncated"])
            result = host.execute({"program": "/usr/bin/cat", "stdin_text": argument, "cwd": directory})
            self.assertEqual(result["stdout"], argument)
            result = host.execute({"program": "false", "cwd": directory})
            self.assertFalse(result["ok"])
            self.assertEqual(result["returncode"], 1)

    def test_user_commands_have_no_new_privileges_and_no_ambient_secrets(self):
        with patch.object(host, "run_bounded_process", return_value=ProcessResult(0, "", "")) as run:
            host.execute({"program": "id", "args": ["-u"], "cwd": "/"})
            self.assertEqual(run.call_args.args[0][:3], ["/usr/bin/setpriv", "--no-new-privs", "--"])
            self.assertEqual(run.call_args.args[0][-1], "-u")
            self.assertEqual(set(run.call_args.kwargs["environment"]), {"PATH", "HOME", "LC_ALL", "TERM"})
            self.assertEqual(run.call_args.kwargs["environment"]["PATH"].split(":"), [*host._PROGRAM_DIRS, str(Path.home() / ".local/bin")])

    def test_rejects_bad_requests_before_start(self):
        invalid = [
            {"program": "sh"}, {"program": "/bin/bash"}, {"program": "sudo"},
            {"program": "../bin/pwd"}, {"program": "id -u"}, {"program": "env"},
            {"program": "pwd", "cwd": "../"}, {"program": "pwd", "cwd": "/dev/null"},
            {"program": "printf", "args": ["bad\x00"]}, {"program": "printf", "args": "x"},
            {"program": "pwd", "action": "sudo"}, {"program": "pwd", "action": "other"},
            {"program": "pwd", "sudo": True}, {"program": "pwd", "approved_command": {}},
            {"program": "pwd", "timeout_seconds": 601}, {"program": "pwd", "timeout_seconds": True},
            {"program": "pwd", "stdin_text": 1}, {"program": "/tmp/exe", "action": "preview"},
        ]
        with patch.object(host, "run_bounded_process") as runner:
            for request in invalid:
                with self.subTest(request=request), self.assertRaises(ValueError):
                    host.execute(request)
            runner.assert_not_called()

    def test_timeout_and_output_limits(self):
        result = host.execute({"program": "sleep", "args": ["10"], "timeout_seconds": 1, "cwd": "/"})
        self.assertEqual(result, {"ok": False, "error": "timeout"})
        result = host.execute({"program": "printf", "args": ["%s", "x" * 40000 + "done"], "cwd": "/"})
        self.assertTrue(result["ok"])
        self.assertTrue(result["stdout"].endswith("done"))
        self.assertTrue(result["stdout_truncated"])
        self.assertFalse(result["stderr_truncated"])
        self.assertLess(len(result["stdout"]), 33000)
        self.assertTrue(result["stdout_truncated"])
        self.assertFalse(result["stderr_truncated"])
        result = host.execute({"program": sys.executable,
                               "args": ["-c", "import sys; sys.stderr.write('x' * 40000)"], "cwd": "/"})
        self.assertTrue(result["ok"])
        self.assertFalse(result["stdout_truncated"])
        self.assertTrue(result["stderr_truncated"])
        with self.assertRaisesRegex(host.HostError, "too large"):
            host._line({"stdin_text": "x" * host._REQUEST}, host._REQUEST)

    def test_cancellation_even_after_output_pipes_close(self):
        read, write = socket.socketpair()
        with read, write, tempfile.TemporaryDirectory() as temp:
            write.close()
            with self.assertRaises(ProcessRunnerError) as raised:
                run_bounded_process(
                    [sys.executable, "-c", "import os,time;os.close(1);os.close(2);time.sleep(20)"],
                    cwd=Path(temp), environment={"PATH": os.defpath}, timeout_seconds=4,
                    max_total_output_bytes=100, cancel_fd=read.fileno(),
                )
            self.assertEqual(raised.exception.kind, "cancelled")

    def test_sudo_must_match_the_reviewed_request_and_never_takes_stdin(self):
        preview = host.execute({"action": "preview", **PRIVILEGED})
        command = preview["command"]
        request = {"action": "sudo", **PRIVILEGED, "approved_command": command}
        with patch.object(host, "run_bounded_process", return_value=ProcessResult(0, "0", "")) as run:
            self.assertTrue(host.execute(request)["ok"])
            self.assertEqual(run.call_args.args[0], ["/usr/bin/sudo", "-n", "--", "/usr/bin/id", "-u"])
            self.assertEqual(run.call_args.kwargs["cwd"], Path("/"))
            self.assertIsNone(run.call_args.kwargs["input"])
            self.assertEqual(run.call_args.kwargs["environment"]["PATH"], ":".join(host._PROGRAM_DIRS))
            for changes in ({"cwd": "/tmp"}, {"args": ["-g"]}, {"stdin_text": "input"},
                            {"timeout_seconds": 60}, {"approved_command": {**command, "user": "other"}},
                            {"approved_command": {**command, "host": "other"}}):
                with self.subTest(fields=changes), self.assertRaises(ValueError):
                    host.execute({**request, **changes})
            run.assert_called_once()


class HostToolTests(HermeticStateMixin, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"MCP_LAB_HOST_GATEWAY": "", "MCP_LAB_HOST_SOCKETS": "{}"}))

    async def test_only_full_connections_can_reach_hosts(self):
        calls = [
            ("host_targets", {"target": "one"}),
            ("host_terminal", {"target": "one", "program": "pwd", "args": []}),
            ("host_sudo", SUDO_TOOL_ARGS),
            ("host_add", {"target": "desk", "ssh": "user@desk"}),
            ("host_remove", {"target": "desk", "confirmed": True}),
        ]
        with patch.object(host, "request") as send:
            for flags in ({"read_only": True}, {"project_management": True}):
                async with Client(create_server(**flags)) as client:
                    for name, args in calls:
                        result = await client.call_tool(name, args)
                        self.assertTrue(result.is_error, name)
            send.assert_not_called()

    async def test_display_names_are_local_to_the_deployment(self):
        names = {"Lab desk": "/run/one.sock", "Узел-2": "/run/two.sock"}
        with patch.dict(os.environ, {"MCP_LAB_HOST_SOCKETS": json.dumps(names)}):
            async with Client(create_server()) as client:
                result = await client.call_tool("host_targets", {})
                self.assertEqual(result.structured_content, {"targets": sorted(names)})
        for bad in ("", " name", "name ", "a/b", "one\ntwo"):
            with patch.dict(os.environ, {"MCP_LAB_HOST_SOCKETS": json.dumps({bad: "/run/one.sock"})}):
                with self.assertRaises(host.HostError):
                    host.sockets()

    async def test_enrollment_helpers_use_one_configured_socket(self):
        env = {"MCP_LAB_HOST_SOCKETS": '{"local":"/tmp/local.sock"}', "MCP_LAB_HOST_GATEWAY": "/tmp/local.sock"}
        with patch.dict(os.environ, env), patch.object(host, "_exchange") as send:
            async with Client(create_server()) as client:
                send.return_value = {"ok": True, "targets": ["Мой ПК"]}
                result = await client.call_tool("host_targets", {})
                self.assertEqual(result.structured_content["targets"], ["local", "Мой ПК"])
                send.assert_awaited_once_with("/tmp/local.sock", {"action": "devices"}, 5)
                send.reset_mock()
                send.return_value = {"ok": True, "target": "desk"}
                result = await client.call_tool("host_add", {"target": "desk", "ssh": "me@desk"})
                self.assertFalse(result.is_error)
                self.assertEqual(send.await_args.args[:2], ("/tmp/local.sock", {
                    "action": "add", "target": "desk", "ssh": "me@desk",
                }))
                await client.call_tool("host_terminal", {"target": "desk", "program": "id", "args": []})
                entry = send.await_args.args[1]
                self.assertEqual((entry["target"], entry["action"], entry["request"]["program"]),
                                 ("desk", "remote", "id"))
                await client.call_tool("host_targets", {"target": "local"})
                self.assertEqual(send.await_args.args[1], {"action": "list"})
                await client.call_tool("host_remove", {"target": "desk", "confirmed": True})
                self.assertEqual(send.await_args.args[1], {"action": "remove", "target": "desk", "confirmed": True})
                send.reset_mock()
                for op, args in (
                    ("host_add", {"target": "local", "ssh": "desk"}),
                    ("host_remove", {"target": "local", "confirmed": True}),
                    ("host_remove", {"target": "desk"}),
                    ("host_remove", {"target": "desk", "confirmed": "true"}),
                ):
                    self.assertTrue((await client.call_tool(op, args)).is_error, op)
                send.assert_not_awaited()

    async def test_transport_timeout_has_safe_error(self):
        with patch("asyncio.open_unix_connection", side_effect=TimeoutError("secret detail")):
            with self.assertRaisesRegex(host.HostError, "command outcome unknown, check state before retrying"):
                await host._exchange("/tmp/test.sock", {"action": "list"}, 1)

    async def test_unavailable_gateway_never_reroutes_or_hides_local(self):
        env = {"MCP_LAB_HOST_SOCKETS": '{"local":"/tmp/local.sock"}'}
        with patch.dict(os.environ, env), patch.object(host, "_exchange") as send:
            with self.assertRaises(host.HostError):
                await host.request("new", {"action": "add", "ssh": "new"})
            send.assert_not_awaited()
            os.environ["MCP_LAB_HOST_GATEWAY"] = "/tmp/gateway.sock"
            send.side_effect = host.HostError("offline")
            reply = await host.request(None, {"action": "devices"})
            self.assertEqual(reply["targets"], ["local"])
            self.assertIn("warning", reply)
            with self.assertRaises(host.HostError):
                await host.request("desk", {"action": "list"})
            self.assertTrue(all(call.args[0] == "/tmp/gateway.sock" for call in send.await_args_list))

    async def test_harness_approval_is_not_a_tool_argument(self):
        messages = []
        elicitation_schemas = []

        async def answer(_context, params):
            messages.append(params.message)
            elicitation_schemas.append(params.model_dump(by_alias=True)["requestedSchema"])
            return ElicitResult(action="accept", content={"approved": True})

        preview = host.execute({"action": "preview", **PRIVILEGED})
        async def send(target, payload):
            if payload.get("action") == "preview":
                return preview
            return {"ok": True}

        for mode in ("auto", "legacy"):
            with self.subTest(mode=mode), patch.object(host, "request", side_effect=send) as sent:
                messages.clear()
                elicitation_schemas.clear()
                async with Client(create_server(), mode=mode, elicitation_callback=answer) as client:
                    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                    self.assertEqual(set(tools["host_sudo"].input_schema["properties"]), {"program", "target", "args"})
                    result = await client.call_tool("host_sudo", SUDO_TOOL_ARGS)
                    self.assertFalse(result.is_error, result.content)
                self.assertEqual(len(messages), 1)
                self.assertEqual(len(elicitation_schemas), 1)
                schema = elicitation_schemas[0]
                self.assertEqual(set(schema), {"type", "properties", "required"})
                self.assertNotIn("title", schema)
                self.assertEqual(schema["required"], ["approved"])
                self.assertEqual(schema["properties"]["approved"]["type"], "boolean")
                for text in ("one", "id", "/usr/bin/id", "-u"):
                    self.assertIn(text, messages[0])
                calls = [c.args for c in sent.await_args_list if c.args[1].get("action") == "sudo"]
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][1]["approved_command"], preview["command"])

    async def test_declined_or_unavailable_approval_never_executes(self):
        async def decline(_context, params):
            return ElicitResult(action="decline")

        preview = host.execute({"action": "preview", **PRIVILEGED})
        for callback in (decline, None):
            with patch.object(host, "request", return_value=preview) as send:
                async with Client(create_server(), elicitation_callback=callback) as client:
                    if callback is None:
                        with self.assertRaisesRegex(MCPError, "elicitation capability"):
                            await client.call_tool("host_sudo", SUDO_TOOL_ARGS)
                    else:
                        result = await client.call_tool("host_sudo", SUDO_TOOL_ARGS)
                        self.assertTrue(result.is_error)
                        injected = await client.call_tool(
                            "host_sudo", {**SUDO_TOOL_ARGS, "consent": {"approved": True}},
                        )
                        self.assertTrue(injected.is_error)
                self.assertFalse(any(c.args[1].get("action") == "sudo" for c in send.await_args_list))

    async def test_unknown_hosts_and_malformed_replies_do_not_fall_back(self):
        with patch.dict(os.environ, {"MCP_LAB_HOST_SOCKETS": "{}"}):
            self.assertEqual(host.sockets(), {})
            with self.assertRaises(ValueError):
                await host.request("unknown", {"program": "pwd"})

        async def reply(reader, writer):
            await reader.readline()
            writer.write(b"{}\n")
            await writer.drain()
            writer.close()

        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "host.sock")
            server = await asyncio.start_unix_server(reply, path)
            with patch.dict(os.environ, {"MCP_LAB_HOST_SOCKETS": json.dumps({"one": path})}):
                async with server:
                    with self.assertRaisesRegex(ValueError, "invalid host response"):
                        await host.request("one", {"program": "pwd"})
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    await host.request("one", {"program": "pwd"})
