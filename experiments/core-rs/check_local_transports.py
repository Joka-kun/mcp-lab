"""Private loopback HTTP and the stdio end of a Tunnel. No hosted credentials."""
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import select
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from catalog_parity import PORTED_TOOLS, PROTOCOL, stdio
from check import RUST, SNAPSHOT, call_params, inventory
from mcp_lab.state import register_workspace

HTTP = [RUST, "server", "run", "--fixture-http-read-only"]
TUNNEL = [RUST, "server", "run", "--fixture-tunnel-read-only"]
SCOPE = "MCP_LAB_SPIKE_WORKSPACE"
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": PROTOCOL, "capabilities": {},
                         "clientInfo": {"name": "local-check", "version": "1"}}}


@contextmanager
def scoped_fixture():
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        base = Path(tmp)
        root, state = base / "fixture", base / "registry"
        root.mkdir(mode=0o700)
        stores = root / "beads"
        stores.mkdir(mode=0o700)
        ids = []
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            for name in ("selected", "other"):
                workspace = root / name
                workspace.mkdir(mode=0o700)
                wid = register_workspace(name, workspace).id
                ids.append(wid)
                store = stores / wid
                store.mkdir(mode=0o700)
                (store / "config.yaml").write_text("issue-prefix: demo\n")
                (store / "issues.json").write_text(json.dumps([{
                    "id": "demo-" + name, "status": "open", "priority": 2,
                    "title": name, "issue_type": "task"}]))
        shutil.copy(state / "state.sqlite3", root / SNAPSHOT)
        env = {"HOME": tmp, "PATH": os.defpath, "MCP_LAB_SPIKE_DIR": str(root), SCOPE: ids[0]}
        before = inventory(env)
        yield env, ids[1]
        if inventory(env) != before:
            raise AssertionError("scoped transport changed the fixture")


@contextmanager
def endpoint(env):
    secret = secrets.token_bytes(32)
    with subprocess.Popen(HTTP, cwd=env["HOME"], env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            proc.stdin.write(secret)
            proc.stdin.flush()
            if not select.select([proc.stdout], [], [], 5)[0]:
                raise TimeoutError("no loopback port")
            line = proc.stdout.readline(8)
            if not line.endswith(b"\n") or not line.strip().isdigit():
                raise AssertionError("server did not print a port")
            port = int(line)
            yield f"http://127.0.0.1:{port}/mcp", "Bearer " + secret.hex()
            proc.stdin.close()
            if proc.wait(timeout=5) or proc.stdout.read() or proc.stderr.read():
                raise AssertionError("unclean shutdown or unexpected server output")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)


class LocalTransport(unittest.TestCase):
    def test_scoped_stdio_matches_python_sdk_http(self):
        with scoped_fixture() as (env, other):
            selected = env[SCOPE]
            reads = [
                call_params("workspace_list"),
                call_params("workspace_metadata_status", {"workspace_id": selected}),
                call_params("dev_tasks", {"workspace_id": selected}),
                call_params("dev_task_search", {"workspace_id": selected, "query": "select"}),
            ]
            refused = [
                call_params("workspace_list", {"profile": "full"}),
                call_params("dev_tasks", {"workspace_id": other}),
                call_params("dev_task_search", {"workspace_id": other}),
                call_params("workspace_metadata_status", {"workspace_id": other}),
                call_params("dev_tasks", {"workspace_id": selected, "path": "/tmp"}),
                call_params("dev_task_create", {"workspace_id": selected}),
                call_params("dev_session_open"), call_params("lab_backup", {"action": "list"}),
                call_params("project_list"), call_params("lab_status"),
            ]
            with stdio(TUNNEL, env, 15, cwd=env["HOME"]) as (client, _):
                client.initialize("tunnel-stdio")
                client.send("notifications/initialized", {})
                self.assertEqual(tuple(client.list_tools()), PORTED_TOOLS)
                results = [client.request("tools/call", args) for args in reads]
                self.assertNotIn(other, json.dumps(results))
                expected = [reply["structuredContent"] for reply in results]
                self.assertEqual([w["id"] for w in expected[0]["result"]], [selected])
                self.assertEqual(expected[1]["workspace_id"], selected)
                for reply in expected[2:]:
                    self.assertEqual([t["id"] for t in reply["result"]], ["demo-selected"])
                for args in refused:
                    reply = client.request("tools/call", args)
                    self.assertTrue(reply["isError"])
                    self.assertNotIn(other, json.dumps(reply))

            async def compare(url, auth):
                async with httpx2.AsyncClient(headers={"Authorization": auth}, trust_env=False) as http:
                    async with streamable_http_client(url, http_client=http) as streams:
                        async with ClientSession(*streams, read_timeout_seconds=5) as client:
                            init = await client.initialize()
                            self.assertEqual(init.protocol_version, PROTOCOL)
                            listing = await client.list_tools()
                            self.assertEqual(tuple(t.name for t in listing.tools), PORTED_TOOLS)
                            for args, want in zip(reads, expected, strict=True):
                                actual = await client.call_tool(**args)
                                self.assertFalse(actual.is_error)
                                self.assertEqual(actual.structured_content, want)
                                self.assertNotIn(other, str(actual))
                            for args in refused:
                                error = await client.call_tool(**args)
                                self.assertTrue(error.is_error)
                                self.assertNotIn(other, str(error))

            with endpoint(env) as (url, auth):
                asyncio.run(asyncio.wait_for(compare(url, auth), timeout=15))

    def test_http_request_and_session_boundaries(self):
        with scoped_fixture() as (env, _), endpoint(env) as (url, auth), \
                httpx2.Client(trust_env=False, timeout=4) as http:
            headers = {"Accept": "application/json, text/event-stream", "Authorization": auth,
                       "Content-Type": "application/json"}
            self.assertEqual(http.post(url, content=b"bad").status_code, 401)
            self.assertEqual(http.post(url, headers=[*headers.items(), ("Authorization", auth)],
                                       json=INITIALIZE).status_code, 401)
            self.assertEqual(http.post(url + "?query", headers=headers, json=INITIALIZE).status_code, 404)
            for key, value in [("Origin", "null"), ("Origin", "https://example.invalid"),
                               ("Host", "example.invalid")]:
                self.assertEqual(http.post(url, headers={**headers, key: value},
                                           json=INITIALIZE).status_code, 403)
            self.assertEqual(http.post(url, headers=headers, content=b"x" * 65537).status_code, 413)
            # Rejected initialization requests must not consume a session slot.
            for _ in range(4):
                duplicate_version = [*headers.items(), ("Mcp-Protocol-Version", PROTOCOL),
                                     ("Mcp-Protocol-Version", PROTOCOL)]
                self.assertEqual(http.post(url, headers=duplicate_version,
                                           json=INITIALIZE).status_code, 400)
            first = http.post(url, headers=headers, json=INITIALIZE)
            self.assertEqual(first.status_code, 200)
            self.assertIn("text/event-stream", first.headers["content-type"])
            sid = first.headers["mcp-session-id"]
            bound = {**headers, "Mcp-Session-Id": sid, "Mcp-Protocol-Version": PROTOCOL}
            ping = {"jsonrpc": "2.0", "id": 2, "method": "ping"}
            for verb in ("GET", "POST", "DELETE"):
                self.assertEqual(http.request(verb, url, headers={**bound, "Authorization":
                                 "Bearer " + secrets.token_hex(32)}).status_code, 401)
            self.assertEqual(http.post(url, headers=headers, json=ping).status_code, 400)
            self.assertEqual(http.post(url, headers={**bound, "Mcp-Session-Id": str(uuid4())},
                                       json=ping).status_code, 404)
            self.assertEqual(http.post(url, headers={**bound, "Mcp-Protocol-Version": "2026-07-28"},
                                       json=ping).status_code, 400)
            with http.stream("GET", url, headers=bound) as events:
                self.assertEqual(events.status_code, 200)
                self.assertIn("text/event-stream", events.headers["content-type"])
                initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
                self.assertEqual(http.post(url, headers=bound, json=initialized).status_code, 202)
                line = next(line for line in events.iter_lines() if line.startswith("data:") and line[5:].strip())
                self.assertEqual(json.loads(line[5:])["method"], "notifications/tools/list_changed")
            self.assertEqual(http.post(url, headers=bound, json=ping).status_code, 200)
            self.assertIn(http.delete(url, headers=bound).status_code, (200, 204))
            self.assertEqual(http.post(url, headers=bound, json=ping).status_code, 404)

    def test_endpoint_keys_session_isolation_and_bounded_admission(self):
        with scoped_fixture() as (env, other), endpoint(env) as (url, auth), \
                endpoint({**env, SCOPE: other}) as (peer, peer_auth), \
                httpx2.Client(trust_env=False, timeout=4) as http:
            headers = {"Accept": "application/json, text/event-stream", "Authorization": auth}
            sessions = []
            for _ in range(4):
                reply = http.post(url, headers=headers, json=INITIALIZE)
                self.assertEqual(reply.status_code, 200)
                sessions.append(reply.headers["mcp-session-id"])
            self.assertEqual(len(set(sessions)), 4)
            self.assertEqual(http.post(url, headers=headers, json=INITIALIZE).status_code, 429)
            selected = {**headers, "Mcp-Session-Id": sessions[0], "Mcp-Protocol-Version": PROTOCOL}
            self.assertEqual(http.delete(peer, headers=selected).status_code, 401)
            self.assertEqual(http.delete(peer, headers={**selected, "Authorization": peer_auth}).status_code, 404)
            duplicate = [*selected.items(), ("Mcp-Session-Id", sessions[1])]
            self.assertEqual(http.delete(url, headers=duplicate).status_code, 400)
            self.assertEqual(http.delete(url, headers=selected).status_code, 204)
            self.assertEqual(http.post(url, headers=headers, json=INITIALIZE).status_code, 200)

    def test_invalid_startup_never_serves(self):
        with scoped_fixture() as (env, _):
            for cmd in (HTTP, TUNNEL):
                for extra in ({SCOPE: ""}, {SCOPE: "selected"}, {SCOPE: str(uuid4())},
                              {"MCP_LAB_STATE_DIR": env["HOME"]}, {"MCP_LAB_SPIKE_WRITABLE": "1"},
                              {"MCP_LAB_SPIKE_BEADS": "1"}, {"MCP_LAB_SPIKE_BEADS": "owner"},
                              {"MCP_LAB_SPIKE_BEADS": "owner", "MCP_LAB_SPIKE_WRITABLE": "1"},
                              {"MCP_LAB_BROKER_SOCKET": "/tmp/unused"}):
                    data = secrets.token_bytes(32) if cmd == HTTP else b""
                    reply = subprocess.run(cmd, env={**env, **extra}, input=data, capture_output=True, timeout=5)
                    self.assertNotEqual(reply.returncode, 0)
                    self.assertFalse(reply.stdout)
            for cmd in (HTTP, [*HTTP, "--read-only"], [RUST, "server", "run"]):
                reply = subprocess.run(cmd, env=env, input=b"", capture_output=True, timeout=5)
                self.assertNotEqual(reply.returncode, 0)
                self.assertFalse(reply.stdout)


if __name__ == "__main__":
    unittest.main()
