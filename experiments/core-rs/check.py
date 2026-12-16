"""Linux stdio differential test. All state and project directories are disposable."""

import json
import math
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from mcp_lab.state import list_workspaces, register_workspace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUST = HERE / "target/release/mcp-lab-core-spike"
SNAPSHOT = "workspace-snapshot.sqlite3"
TOOL = json.loads((HERE / "workspace_list.json").read_text())
COMMANDS = {
    "core": [Path(sys.executable).with_name("mcp-lab"), "--root", ROOT, "server", "run", "--read-only"],
    "python": [sys.executable, HERE / "reference.py"],
    "rust": [RUST],
}
INIT = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "check", "version": "1"}}
CALL = {"name": "workspace_list", "arguments": {}}


@contextmanager
def fixture(populated=True):
    with tempfile.TemporaryDirectory(prefix="core-spike-") as tmp:
        base = Path(tmp).resolve()
        source, copy = base / "registry", base / "снимок #?%"
        copy.mkdir(mode=0o700)
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(source)}):
            if list_workspaces():
                raise AssertionError("not a fresh registry")
            if populated:
                for name in ['Зета "Ё"', "Beta", "alpha"]:
                    path = base / (name + " проект")
                    path.mkdir()
                    register_workspace(name, path)
                # Reading a registry must also work if the project is no longer mounted.
                path.rmdir()
        shutil.copy(source / "state.sqlite3", copy / SNAPSHOT)
        yield {"HOME": str(base), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(source),
               "MCP_LAB_SPIKE_DIR": str(copy)}


def deadline(*_):
    raise TimeoutError("stdio exchange timed out")


class Session:
    def __init__(self, process):
        self.proc = process
        self.changed = 0
        self.seq = 0

    def send(self, method, params, **extra):
        data = {"jsonrpc": "2.0", "method": method, "params": params, **extra}
        self.proc.stdin.write(json.dumps(data).encode() + b"\n")
        self.proc.stdin.flush()

    def rpc(self, method, params):
        self.seq += 1
        self.send(method, params, id=self.seq)
        while True:
            msg = json.loads(self.proc.stdout.readline())
            if msg.get("jsonrpc") != "2.0":
                raise AssertionError("invalid JSON-RPC response")
            if msg.get("method") == "notifications/tools/list_changed":
                self.changed += 1
                continue
            if msg.get("id") != self.seq:
                raise AssertionError("unexpected response id")
            return msg


@contextmanager
def server(kind, env):
    previous = signal.signal(signal.SIGALRM, deadline)
    signal.alarm(12)
    start = perf_counter_ns()
    try:
        with subprocess.Popen(COMMANDS[kind], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                session = Session(proc)
                info = session.rpc("initialize", INIT)["result"]
                init = perf_counter_ns()
                if info["protocolVersion"] != INIT["protocolVersion"]:
                    raise AssertionError("protocol mismatch")
                session.send("notifications/initialized", {})
                tools = session.rpc("tools/list", {})["result"]["tools"]
                listed = perf_counter_ns()
                if [x for x in tools if x["name"] == TOOL["name"]] != [TOOL]:
                    raise AssertionError("workspace_list descriptor drift")
                if kind != "core" and len(tools) != 1:
                    raise AssertionError("unexpected tool surface")
                if kind != "python" and not info["capabilities"]["tools"].get("listChanged"):
                    raise AssertionError("missing listChanged capability")
                yield session, {"init_ms": (init - start) / 1e6, "list_ms": (listed - init) / 1e6,
                                "tools": len(tools)}
                if kind != "python" and session.changed != 1:
                    raise AssertionError("expected exactly one list_changed notification")
                proc.stdin.close()
                if proc.wait(timeout=3) != 0:
                    raise AssertionError("unclean shutdown")
            finally:
                if proc.poll() is None:
                    proc.kill()
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def sample(kind, env, warm=0):
    with server(kind, env) as (session, metrics):
        start = perf_counter_ns()
        value = session.rpc("tools/call", CALL)["result"]
        metrics["first_ms"] = (perf_counter_ns() - start) / 1e6
        if value["isError"]:
            raise AssertionError("workspace_list failed")
        rss = Path(f"/proc/{session.proc.pid}/status").read_text().split("VmRSS:")[1]
        metrics["rss_kib"] = int(rss.split()[0])
        metrics["warm_ms"] = []
        for _ in range(warm):
            start = perf_counter_ns()
            reply = session.rpc("tools/call", CALL)["result"]
            metrics["warm_ms"].append((perf_counter_ns() - start) / 1e6)
            if value != reply:
                raise AssertionError("repeated read changed")
        return value, metrics


def inventory(env):
    return {p.name: (p.stat().st_mtime_ns, p.read_bytes())
            for p in Path(env["MCP_LAB_SPIKE_DIR"]).iterdir()}


class Contract(unittest.TestCase):
    def test_exact_results(self):
        for populated in (False, True):
            with self.subTest(populated=populated), fixture(populated) as env:
                before = inventory(env)
                expected, _ = sample("core", env)
                names = [row["name"] for row in expected["structuredContent"]["result"]]
                self.assertEqual(names, ["alpha", "Beta", 'Зета "Ё"'] if populated else [])
                for kind in ("python", "rust"):
                    self.assertEqual(sample(kind, env, warm=2)[0], expected)
                self.assertEqual(inventory(env), before)

    def test_deny_other_calls(self):
        with fixture() as env:
            before = inventory(env)
            with server("rust", env) as (session, _):
                for request in ({"name": "unknown"}, {"name": "workspace_unregister"},
                                {"name": "workspace_list", "arguments": {"path": "outside"}}):
                    reply = session.rpc("tools/call", request)
                    self.assertIn("error", reply)
                self.assertFalse(session.rpc("tools/call", CALL)["result"]["isError"])
            self.assertEqual(inventory(env), before)

    def test_snapshot_only(self):
        with fixture() as env:
            env.pop("MCP_LAB_SPIKE_DIR")
            result = subprocess.run([RUST], env=env, input=b"", capture_output=True, timeout=3)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"MCP_LAB_SPIKE_DIR", result.stderr)

    def test_invalid_snapshots_fail_closed(self):
        for case in ("missing", "symlink", "public", "journal", "old", "new", "relative", "traversal"):
            with self.subTest(case=case), fixture() as env:
                db = Path(env["MCP_LAB_SPIKE_DIR"]) / SNAPSHOT
                if case in ("missing", "symlink"):
                    db.unlink()
                    if case == "symlink":
                        db.symlink_to(Path(env["MCP_LAB_STATE_DIR"]) / "state.sqlite3")
                elif case == "public":
                    db.chmod(0o644)
                elif case == "journal":
                    db.with_name(SNAPSHOT + "-wal").touch()
                else:
                    with closing(sqlite3.connect(db)) as conn:
                        if case in ("old", "new"):
                            conn.execute("PRAGMA user_version = 9" if case == "old" else "PRAGMA user_version = 11")
                        else:
                            root = "relative" if case == "relative" else "/tmp/../outside"
                            conn.execute("UPDATE workspaces SET root_path=? WHERE name='alpha'", (root,))
                        conn.commit()
                before = inventory(env)
                with server("rust", env) as (session, _):
                    failure = session.rpc("tools/call", CALL)["result"]
                    self.assertTrue(failure["isError"])
                    self.assertNotIn(env["HOME"], json.dumps(failure))
                self.assertEqual(inventory(env), before)


def benchmark(rounds=20, warm=25):
    samples = {kind: [] for kind in COMMANDS}
    order = list(COMMANDS)
    with fixture() as env:
        before = inventory(env)
        expected = sample("core", env)[0]
        for _ in range(rounds):
            order = order[1:] + order[:1]
            for kind in order:
                value, metrics = sample(kind, env, warm)
                if value != expected:
                    raise AssertionError("differential mismatch")
                samples[kind].append(metrics)
        if inventory(env) != before:
            raise AssertionError("snapshot changed")
    for kind, group in samples.items():
        stats = {"variant": kind, "tools": group[0]["tools"]}
        for key in ("init_ms", "list_ms", "first_ms", "warm_ms", "rss_kib"):
            values = sorted(x for row in group for x in (row[key] if key == "warm_ms" else [row[key]]))
            stats[key] = {"n": len(values), "p50": round(median(values), 4),
                          "p95": round(values[math.ceil(0.95 * len(values)) - 1], 4)}
        print(json.dumps(stats), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--bench"]:
        benchmark()
    else:
        unittest.main()
