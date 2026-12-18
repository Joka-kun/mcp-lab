"""Linux stdio differential test. All state and project directories are disposable."""

import json
import math
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from catalog_parity import PORTED_TOOLS, PROFILES, stdio

from mcp_lab.projects import attach_project
from mcp_lab.state import _SCHEMA_VERSION as SCHEMA_VERSION
from mcp_lab.state import list_workspaces, register_workspace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUST = HERE / "target/release/mcp-lab-core-spike"
SNAPSHOT = "workspace-snapshot.sqlite3"
INVENTORIES = ("workspace_list", "project_list")
TOOLS = {name: json.loads((HERE / f"{name}.json").read_text()) for name in PORTED_TOOLS}
CORE = [Path(sys.executable).with_name("mcp-lab"), "--root", ROOT, "server", "run"]
PREVIEW = "workspace_unregister_preview"
PREVIEW_ERROR = {"isError": True, "content": [{"text": f"Error executing tool {PREVIEW}", "type": "text"}]}
COMMANDS = {
    "core": [*CORE, *PROFILES["read_only"]],
    "python": [sys.executable, HERE / "reference.py"],
    "rust": [RUST],
}


def call_params(name, arguments=None):
    return {"name": name, "arguments": {} if arguments is None else arguments}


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


# (path_available, project_references, queued, running, awaiting_candidate)
PREVIEW_CASES = {
    "Свободный": (True, 0, 0, 0, 0),
    "attached": (True, 1, 0, 0, 0),
    "queued": (True, 0, 2, 0, 0),
    "running": (True, 0, 0, 1, 0),
    "awaiting": (True, 0, 0, 0, 1),
    "busy": (True, 1, 1, 1, 1),
    "offline": (False, 0, 0, 0, 0),
    "link": (False, 0, 0, 0, 0),
    "file": (False, 0, 0, 0, 0),
}


@contextmanager
def component_fixture():
    with fixture() as env:
        env["MCP_LAB_ROOT"] = str(ROOT)
        env["MCP_LAB_COMPONENTS_MANIFEST"] = str(ROOT / "versions" / "components.lock.json")
        yield env


@contextmanager
def preview_fixture():
    with tempfile.TemporaryDirectory(prefix="core-spike-preview-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        source, copy = base / "registry", base / "fixture"
        copy.mkdir(mode=0o700)
        paths = {name: copy / "registered" / name for name in PREVIEW_CASES}
        paths.update({"outside": base / "outside", "via-link": copy / "parent" / "nested"})
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(source)}):
            ids = {}
            for name, path in paths.items():
                path.mkdir(parents=True)
                ids[name] = register_workspace(name, path).id

        paths["offline"].rmdir()
        paths["link"].rmdir()
        paths["link"].symlink_to(paths["Свободный"], target_is_directory=True)
        paths["file"].rmdir()
        paths["file"].write_text("only test data")
        parent = paths["via-link"].parent
        parent.rename(base / "moved-parent")
        parent.symlink_to(base / "moved-parent", target_is_directory=True)
        with closing(sqlite3.connect(source / "state.sqlite3")) as db:
            db.executemany("INSERT INTO projects(id, name, workspace_id) VALUES (?, ?, ?)",
                           [(f"fixture-{name}", name, ids[name]) for name in ("attached", "busy")])
            rows = [
                ("queued", "queued"), ("queued", "queued"), ("running", "running"),
                ("awaiting", "awaiting_candidate"), ("busy", "queued"), ("busy", "running"),
                ("busy", "awaiting_candidate"), ("Свободный", "verified"), ("Свободный", "interrupted"),
            ]
            db.executemany("INSERT INTO workflow_runs(id, status, payload) VALUES (?, ?, ?)",
                           [(f"fake-{index}", status, json.dumps({"workspace_id": ids[name]}))
                            for index, (name, status) in enumerate(rows)])
            db.execute("INSERT INTO workflow_runs(id, status, payload) VALUES ('no-binding', 'queued', '{}')")
            db.commit()
        shutil.copy(source / "state.sqlite3", copy / SNAPSHOT)
        yield {"HOME": str(base), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(source),
               "MCP_LAB_SPIKE_DIR": str(copy)}, ids, paths


def verify_inventory(kind, tools, expected):
    missing = [name for name in expected if name not in tools]
    changed = [name for name, descriptor in expected.items()
               if name in tools and tools[name] != descriptor]
    if missing or changed:
        raise AssertionError(f"{kind}: inventory tool descriptor drift "
                             f"(missing={missing}, changed={changed})")
    actual_order = [name for name in tools if name in expected]
    if actual_order != list(expected):
        first = next(i for i, (actual, wanted) in enumerate(zip(actual_order, expected))
                     if actual != wanted)
        raise AssertionError(f"{kind}: inventory tool order drift at index {first} "
                             f"(expected={list(expected)[first]!r}, actual={actual_order[first]!r})")
    if kind == "rust" and len(tools) != len(expected):
        raise AssertionError(f"{kind}: unexpected tool surface "
                             f"({len(tools) - len(expected)} extra tools)")


@contextmanager
def server(kind, env, command=None, *, stderr=None):
    with stdio(command or COMMANDS[kind], env, 12, stderr=stderr, shutdown_seconds=3) as (session, start):
        session.initialize("check")
        init = perf_counter_ns()
        session.send("notifications/initialized", {})
        tools = session.list_tools()
        listed = perf_counter_ns()
        # The small timing control has no writer, session or operator policy.
        timing_excluded = {"workspace_rename", "dev_session_open", "dev_results", "dev_queue",
                           "dev_test_profiles", "workspace_metadata_status", "workspace_store_migration_preview", "dev_git_status", "dev_read_file",
                           "project_git_inspect", "project_git_branches", "project_git_history",
                           "project_git_remotes", "project_git_validate", "openspec_instructions"}
        expected = TOOLS if kind != "python" else {k: v for k, v in TOOLS.items() if k not in timing_excluded}
        verify_inventory(kind, tools, expected)
        if kind != "python" and not session.list_changed:
            raise AssertionError("missing listChanged capability")
        yield session, {"init_ms": (init - start) / 1e6, "list_ms": (listed - init) / 1e6,
                        "tools": len(tools)}


def successful_read(session, name, arguments=None):
    value = session.request("tools/call", call_params(name, arguments))
    if value["isError"]:
        raise AssertionError(f"{name} failed")
    return value


def sample(kind, env, warm=0, *, name="project_list", command=None):
    with server(kind, env, command) as (session, metrics):
        start = perf_counter_ns()
        value = successful_read(session, name)
        metrics["first_ms"] = (perf_counter_ns() - start) / 1e6
        rss = Path(f"/proc/{session.process.pid}/status").read_text().split("VmRSS:")[1]
        metrics["rss_kib"] = int(rss.split()[0])
        metrics["warm_ms"] = []
        for _ in range(warm):
            start = perf_counter_ns()
            reply = successful_read(session, name)
            metrics["warm_ms"].append((perf_counter_ns() - start) / 1e6)
            if value != reply:
                raise AssertionError("repeated read changed")
        return value, metrics


def concurrent_reads(session, name, count, expected, arguments=None):
    """Issue one bounded burst over a single stdio connection.

    Drain output while a writer sends requests, so pipe backpressure cannot
    deadlock the client. The enclosing stdio context owns the deadline and
    reaps the child on failure; no independent server or state is introduced.
    The same argument object is sent for each request.
    """
    if not 1 <= count <= 100:
        raise ValueError("burst size must be from 1 to 100")
    params = call_params(name, arguments or {})
    ids = range(session.seq + 1, session.seq + count + 1)
    session.seq += count
    pending = set(ids)
    errors = []

    def send():
        try:
            for request_id in ids:
                session.send("tools/call", params, id=request_id)
        except Exception as error:
            errors.append(error)

    writer = threading.Thread(target=send, daemon=True)
    started = perf_counter_ns()
    writer.start()
    latencies = []
    while pending:
        message = session.read()
        if message is None:
            raise AssertionError("server closed during concurrent reads")
        if "method" in message:
            session.notice(message)
            continue
        request_id = message.get("id")
        if type(request_id) is not int or request_id not in pending:
            raise AssertionError("unexpected or repeated concurrent response ID")
        if "error" in message or message.get("result") != expected:
            raise AssertionError("concurrent read differs from the Python oracle")
        pending.remove(request_id)
        latencies.append((perf_counter_ns() - started) / 1e6)
    writer.join(timeout=1)
    if writer.is_alive() or errors:
        raise AssertionError("concurrent request writer did not finish")
    return latencies, (perf_counter_ns() - started) / 1e6


def inventory(env, key="MCP_LAB_SPIKE_DIR"):
    base = Path(env[key])
    result = {}
    for path in base.rglob("*"):
        info = path.lstat()
        data = path.read_bytes() if stat.S_ISREG(info.st_mode) else None
        result[str(path.relative_to(base))] = info.st_mode, info.st_mtime_ns, info.st_nlink, data
    return result


class Contract(unittest.TestCase):
    def test_inventory_drift_diagnostics(self):
        expected = {"a": {"name": "a"}, "b": {"name": "b"}}
        verify_inventory("rust", expected, expected)
        verify_inventory("core", {**expected, "extra": {}}, expected)
        with self.assertRaisesRegex(AssertionError, r"rust:.*missing=\['b'\]"):
            verify_inventory("rust", {"a": expected["a"]}, expected)
        with self.assertRaisesRegex(AssertionError, r"core:.*changed=\['a'\]"):
            verify_inventory("core", {**expected, "a": {}}, expected)
        with self.assertRaisesRegex(AssertionError, r"rust:.*index 0.*expected='a'.*actual='b'"):
            verify_inventory("rust", {"b": expected["b"], "a": expected["a"]}, expected)
        with self.assertRaisesRegex(AssertionError, r"rust:.*1 extra tools"):
            verify_inventory("rust", {**expected, "extra": {}}, expected)

    def test_concurrent_inventory(self):
        with fixture() as env:
            before = inventory(env)
            with server("core", env) as (session, _):
                expected = successful_read(session, "project_list")
                concurrent_reads(session, "project_list", 32, expected)
                self.assertEqual(successful_read(session, "project_list"), expected)
            with server("rust", env) as (session, _):
                concurrent_reads(session, "project_list", 32, expected)
                self.assertEqual(successful_read(session, "project_list"), expected)
            self.assertEqual(inventory(env), before)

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

    def test_developer_components_exact_results(self):
        with component_fixture() as env:
            before = inventory(env)
            with server("core", env) as (session, _):
                expected = successful_read(session, "developer_components")
            superpowers = next(
                row for row in expected["structuredContent"]["result"]
                if row["id"] == "superpowers"
            )
            self.assertEqual(superpowers["integrity"], "verified")
            self.assertTrue(superpowers["integrity_verified"])
            self.assertNotIn("candidate_version", superpowers)
            for kind in ("python", "rust"):
                with server(kind, env) as (session, _):
                    for _ in range(3):
                        self.assertEqual(successful_read(session, "developer_components"), expected)
            self.assertEqual(inventory(env), before)

    def test_deny_other_calls(self):
        with fixture() as env:
            before = inventory(env)
            with server("rust", env) as (session, _):
                for name in ("unknown", "workspace_unregister", "project_import", "project_move"):
                    resp = session.rpc("tools/call", {"name": name})
                    self.assertTrue("error" in resp or resp.get("result", {}).get("isError"))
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
                            invalid_version = SCHEMA_VERSION - 1 if case == "old" else SCHEMA_VERSION + 1
                            conn.execute(f"PRAGMA user_version = {invalid_version}")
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


class PreviewContract(unittest.TestCase):
    def test_exact_preview_in_all_profiles(self):
        with preview_fixture() as (env, ids, paths):
            before = inventory(env)
            rust_env = {**env, "MCP_LAB_STATE_DIR": str(Path(env["HOME"]) / "must-stay-missing")}
            names = [*PREVIEW_CASES, "not-registered", f"queued [{ids['queued'][:8]}]"]
            inputs = {name: {"workspace_id": ids.get(name, name)} for name in names}
            for profile, flags in PROFILES.items():
                with self.subTest(profile=profile):
                    with server("core", env, [*CORE, *flags]) as (session, _):
                        expected = {name: successful_read(session, PREVIEW, args) for name, args in inputs.items()}
                    with server("rust", rust_env) as (session, _):
                        for name, args in inputs.items():
                            with self.subTest(workspace=name):
                                result = successful_read(session, PREVIEW, args)
                                self.assertEqual(result, expected[name])
                                found = name in PREVIEW_CASES
                                available, projects, queued, running, awaiting = PREVIEW_CASES.get(
                                    name, (None, 0, 0, 0, 0))
                                self.assertEqual(result["structuredContent"], {
                                    "id": args["workspace_id"], "found": found,
                                    "name": name if found else None, "path": str(paths[name]) if found else None,
                                    "path_available": available, "project_references": projects,
                                    "queued_workflows": queued, "running_workflows": running,
                                    "awaiting_candidate_workflows": awaiting,
                                    "can_unregister": found and not any((projects, queued, running, awaiting)),
                                })
            self.assertEqual(inventory(env), before)
            self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())

    def test_preview_fails_closed_outside_the_fixture(self):
        with preview_fixture() as (env, ids, _):
            before = inventory(env)
            outside = [{"workspace_id": ids[name]} for name in ("outside", "via-link")]
            blank = {"workspace_id": " \x1c\t"}
            with server("core", env, stderr=subprocess.DEVNULL) as (session, _):
                for args in outside:
                    self.assertTrue(successful_read(session, PREVIEW, args)["structuredContent"]["path_available"])
                self.assertEqual(session.request("tools/call", call_params(PREVIEW, blank)), PREVIEW_ERROR)
            with server("rust", env) as (session, _):
                for args in [*outside, blank]:
                    self.assertEqual(session.request("tools/call", call_params(PREVIEW, args)), PREVIEW_ERROR)
                for args in ({}, {"workspace_id": 42}, {"workspace_id": None}):
                    self.assertEqual(session.request("tools/call", call_params(PREVIEW, args)), {
                        "isError": True, "content": [{
                            "type": "text", "text": f"{PREVIEW} requires a string workspace_id",
                        }],
                    })
                reply = session.rpc("tools/call", call_params(PREVIEW, {
                    "workspace_id": ids["queued"], "path": env["HOME"],
                }))
                self.assertTrue(reply.get("error", {}).get("code") == -32602 or reply.get("result", {}).get("isError"))
                denied = session.rpc("tools/call", call_params("workspace_unregister", {
                    "workspace_id": ids["offline"], "confirm_name": "offline",
                }))
                self.assertTrue(denied.get("error", {}).get("code") == -32602 or denied.get("result", {}).get("isError"))
                self.assertTrue(successful_read(session, PREVIEW, {
                    "workspace_id": ids["offline"],
                })["structuredContent"]["found"])
            self.assertEqual(inventory(env), before)


def benchmark(rounds=20, warm=25, *, name="project_list", make_fixture=fixture,
              core_command=None, expected_rows=None, variants=("core", "python", "rust")):
    samples = {kind: [] for kind in variants}
    order = list(samples)
    with make_fixture() as env:
        before = inventory(env)
        expected = sample("core", env, name=name, command=core_command)[0]
        if expected_rows is not None:
            rows = expected["structuredContent"]["result"]
            if not isinstance(rows, list) or len(rows) != expected_rows:
                raise AssertionError("MCP reply row count differs from the fixture")
        for _ in range(rounds):
            order = order[1:] + order[:1]
            for kind in order:
                value, metrics = sample(
                    kind, env, warm, name=name,
                    command=core_command if kind == "core" else None,
                )
                if value != expected:
                    raise AssertionError("differential mismatch")
                samples[kind].append(metrics)
        if inventory(env) != before:
            raise AssertionError("snapshot changed")
    for kind, group in samples.items():
        stats = {"variant": kind, "tools": group[0]["tools"], "operation": name}
        if expected_rows is not None:
            stats["rows"] = expected_rows
        for key in ("init_ms", "list_ms", "first_ms", "warm_ms", "rss_kib"):
            values = sorted(x for row in group for x in (row[key] if key == "warm_ms" else [row[key]]))
            stats[key] = {"n": len(values), "p50": round(median(values), 4),
                          "p95": round(values[math.ceil(0.95 * len(values)) - 1], 4),
                          "p99": round(values[math.ceil(0.99 * len(values)) - 1], 4)}
        print(json.dumps(stats), flush=True)


def benchmark_concurrent(rounds=3):
    """Same read-only fixture and wire contract; measure burst completion."""
    with fixture() as env:
        before = inventory(env)
        expected = sample("core", env)[0]
        for count in (1, 8, 32, 100):
            for kind in ("core", "rust") if count in (1, 32) else ("rust", "core"):
                values = []
                elapsed = 0.0
                with server(kind, env) as (session, metrics):
                    for _ in range(rounds):
                        latencies, duration = concurrent_reads(
                            session, "project_list", count, expected,
                        )
                        values.extend(latencies)
                        elapsed += duration
                values.sort()
                print(json.dumps({
                    "variant": kind, "tools": metrics["tools"],
                    "operation": "project_list", "concurrency": count,
                    "n": len(values),
                    "requests_per_second": round(len(values) * 1000 / elapsed, 2),
                    "burst_response_ms": {
                        "p50": round(median(values), 4),
                        "p95": round(values[math.ceil(0.95 * len(values)) - 1], 4),
                        "p99": round(values[math.ceil(0.99 * len(values)) - 1], 4),
                    },
                }), flush=True)
        if inventory(env) != before:
            raise AssertionError("snapshot changed")


if __name__ == "__main__":
    if sys.argv[1:] == ["--bench"]:
        benchmark()
    elif sys.argv[1:] == ["--bench-concurrent"]:
        benchmark_concurrent()
    else:
        unittest.main()
