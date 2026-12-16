"""Linux stdio differential test. All state and project directories are disposable."""

import json
import math
import os
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from mcp_lab.projects import attach_project
from mcp_lab.state import list_workspaces, register_workspace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUST = HERE / "target/release/mcp-lab-core-spike"
SNAPSHOT = "workspace-snapshot.sqlite3"
INVENTORIES = ("workspace_list", "project_list")
TOOLS = {name: json.loads((HERE / f"{name}.json").read_text())
         for name in (*INVENTORIES, "developer_skills_list")}
COMMANDS = {
    "core": [Path(sys.executable).with_name("mcp-lab"), "--root", ROOT, "server", "run", "--read-only"],
    "python": [sys.executable, HERE / "reference.py"],
    "rust": [RUST],
}
INIT = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "check", "version": "1"}}


def call_params(name):
    return {"name": name, "arguments": {}}


def git(base, work, *args):
    env = {"HOME": str(base), "PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run(["git", "-C", work, *args], env=env, check=True, timeout=5)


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
                paths = {}
                for name in ['Зета "Ё"', "Beta", "alpha"]:
                    path = base / (name + " проект")
                    path.mkdir()
                    register_workspace(name, path)
                    paths[name] = path

                local = paths['Зета "Ё"']
                linked = paths["Beta"]
                for path in (local, linked):
                    git(base, path, "init", "--quiet")
                git(base, linked, "remote", "add", "upstream", "https://github.com/example/linked.git")
                attach_project('Зета "Ё"', path=local, repository=None, remote=None)
                attach_project("BETA", path=None, repository="example/Remote", remote=None)
                attach_project("bEtA", path=linked, repository="example/Linked", remote="upstream")
                # A detached checkout is still visible as stored registry metadata.
                local.rename(base / "offline checkout")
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
def server(kind, env, command=None, *, stderr=None):
    previous = signal.signal(signal.SIGALRM, deadline)
    signal.alarm(12)
    start = perf_counter_ns()
    try:
        with subprocess.Popen(command or COMMANDS[kind], env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr) as proc:
            try:
                session = Session(proc)
                info = session.rpc("initialize", INIT)["result"]
                init = perf_counter_ns()
                if info["protocolVersion"] != INIT["protocolVersion"]:
                    raise AssertionError("protocol mismatch")
                session.send("notifications/initialized", {})
                tools = session.rpc("tools/list", {})["result"]["tools"]
                listed = perf_counter_ns()
                if {x["name"]: x for x in tools if x["name"] in TOOLS} != TOOLS:
                    raise AssertionError("inventory tool descriptor drift")
                if kind != "core" and len(tools) != len(TOOLS):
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


def successful_read(session, name):
    value = session.rpc("tools/call", call_params(name))["result"]
    if value["isError"]:
        raise AssertionError(f"{name} failed")
    return value


def sample(kind, env, warm=0, *, name="project_list", command=None):
    with server(kind, env, command) as (session, metrics):
        start = perf_counter_ns()
        value = successful_read(session, name)
        metrics["first_ms"] = (perf_counter_ns() - start) / 1e6
        rss = Path(f"/proc/{session.proc.pid}/status").read_text().split("VmRSS:")[1]
        metrics["rss_kib"] = int(rss.split()[0])
        metrics["warm_ms"] = []
        for _ in range(warm):
            start = perf_counter_ns()
            reply = successful_read(session, name)
            metrics["warm_ms"].append((perf_counter_ns() - start) / 1e6)
            if value != reply:
                raise AssertionError("repeated read changed")
        return value, metrics


def inventory(env, key="MCP_LAB_SPIKE_DIR"):
    base = Path(env[key])
    result = {}
    for path in base.rglob("*"):
        info = path.lstat()
        data = path.read_bytes() if stat.S_ISREG(info.st_mode) else None
        result[str(path.relative_to(base))] = info.st_mode, info.st_mtime_ns, info.st_nlink, data
    return result


class Contract(unittest.TestCase):
    def test_exact_results(self):
        for populated in (False, True):
            with self.subTest(populated=populated), fixture(populated) as env:
                before = inventory(env)
                with server("core", env) as (session, _):
                    expected = {name: successful_read(session, name) for name in INVENTORIES}
                workspaces = expected["workspace_list"]["structuredContent"]["result"]
                projects = expected["project_list"]["structuredContent"]["result"]
                self.assertEqual([row["name"] for row in workspaces], ["alpha", "Beta", 'Зета "Ё"'] if populated else [])
                if populated:
                    self.assert_project_projection(projects, workspaces)
                else:
                    self.assertEqual(projects, [])
                for kind in ("python", "rust"):
                    with server(kind, env) as (session, _):
                        for _ in range(3):
                            for name, result in expected.items():
                                self.assertEqual(successful_read(session, name), result)
                self.assertEqual(inventory(env), before)

    def assert_project_projection(self, rows, workspaces):
        self.assertEqual([row["name"].lower() for row in rows], ["beta", "beta", 'зета "ё"'])
        self.assertLess(rows[0]["id"], rows[1]["id"])
        by_mode = {row["mode"]: row for row in rows}
        self.assertEqual(set(by_mode), {"local", "github", "hybrid"})
        for row in rows:
            self.assertEqual(set(row), {"id", "name", "mode", "workspace_id", "path", "repository", "remote"})
        by_name = {row["name"]: row for row in workspaces}
        for mode, name in (("local", 'Зета "Ё"'), ("hybrid", "Beta")):
            for field, workspace_field in (("workspace_id", "id"), ("path", "path")):
                self.assertEqual(by_mode[mode][field], by_name[name][workspace_field])
        self.assertFalse(Path(by_mode["local"]["path"]).exists())
        self.assertIsNone(by_mode["local"]["repository"])
        self.assertIsNone(by_mode["local"]["remote"])
        self.assertEqual(by_mode["github"]["repository"], "example/remote")
        for field in ("path", "workspace_id", "remote"):
            self.assertIsNone(by_mode["github"][field])
        self.assertEqual(by_mode["hybrid"]["repository"], "example/linked")
        self.assertEqual(by_mode["hybrid"]["remote"], "upstream")

    def test_deny_other_calls(self):
        with fixture() as env:
            before = inventory(env)
            with server("rust", env) as (session, _):
                for name in ("unknown", "workspace_unregister", "project_attach", "project_import", "project_move"):
                    self.assertIn("error", session.rpc("tools/call", {"name": name}))
                for name in INVENTORIES:
                    invalid = {"name": name, "arguments": {"path": "outside"}}
                    self.assertIn("error", session.rpc("tools/call", invalid))
                    successful_read(session, name)
            self.assertEqual(inventory(env), before)

    def test_snapshot_only(self):
        with fixture() as env:
            env.pop("MCP_LAB_SPIKE_DIR")
            result = subprocess.run([RUST], env=env, input=b"", capture_output=True, timeout=3)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"MCP_LAB_SPIKE_DIR", result.stderr)

    def test_invalid_snapshots_fail_closed(self):
        for case in ("missing", "symlink", "public", "journal", "dangling_journal",
                     "old", "new", "relative", "traversal"):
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
                elif case == "dangling_journal":
                    db.with_name(SNAPSHOT + "-wal").symlink_to(db.with_name("absent"))
                else:
                    with closing(sqlite3.connect(db)) as conn:
                        if case in ("old", "new"):
                            conn.execute("PRAGMA user_version = 9" if case == "old" else "PRAGMA user_version = 11")
                        else:
                            root = "relative" if case == "relative" else "/tmp/../outside"
                            conn.execute("UPDATE workspaces SET root_path=? WHERE name='Beta'", (root,))
                        conn.commit()
                before = inventory(env)
                with server("rust", env) as (session, _):
                    for name in INVENTORIES:
                        failure = session.rpc("tools/call", call_params(name))["result"]
                        self.assertTrue(failure["isError"])
                        self.assertNotIn(env["HOME"], json.dumps(failure))
                self.assertEqual(inventory(env), before)


def benchmark(rounds=20, warm=25, *, name="project_list", make_fixture=fixture, core_command=None):
    samples = {"python": [], "rust": []}
    order = list(samples)
    with make_fixture() as env:
        before = inventory(env)
        expected = sample("core", env, name=name, command=core_command)[0]
        for _ in range(rounds):
            order = order[1:] + order[:1]
            for kind in order:
                value, metrics = sample(kind, env, warm, name=name)
                if value != expected:
                    raise AssertionError("differential mismatch")
                samples[kind].append(metrics)
        if inventory(env) != before:
            raise AssertionError("snapshot changed")
    for kind, group in samples.items():
        stats = {"variant": kind, "tools": group[0]["tools"], "operation": name}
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
