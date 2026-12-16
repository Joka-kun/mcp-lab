"""Real Rust and Python dev_queue calls on one closed registry/Git fixture."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, contextmanager, ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from mcp_lab import run_store
from mcp_lab.state import register_workspace

from catalog_parity import PROFILES
from check import CORE, RUST, SNAPSHOT, git, server
from check_broker_transport import broker_fixture, records
from check_capacity import config_for, PRIVATE
from check_project_catalog import call, repo_at
from check_workflow_contract import workflow_fixture, STALE, BAD_SCOPE


QUEUE = "dev_queue"
DTO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{6})?\+00:00\Z")
DISABLED = "explicitly enabled closed fixture"
UNAVAILABLE = "invalid or unavailable closed queue fixture"
REQUIRE_PROFILE_NULL = False


def state_footprint(*databases):
    return [(path.read_bytes(), path.stat().st_mode, path.stat().st_ctime_ns, path.stat().st_mtime_ns,
             tuple(Path(f"{path}{suffix}").exists() for suffix in ("-wal", "-shm", "-journal")))
            for path in databases]


def refresh(database, fixture):
    for suffix in ("-wal", "-shm", "-journal"):
        if Path(f"{database}{suffix}").exists():
            raise AssertionError("real Python source must be closed before snapshotting")
    staging = fixture / ".refresh"
    shutil.copyfile(database, staging)
    staging.chmod(0o600)
    staging.replace(fixture / SNAPSHOT)


@contextmanager
def queue_fixture():
    with workflow_fixture(checkout_inside_registry=True) as data:
        base, env, database, checkout, workspace, other, head, terminal, former = data
        root = database.parent
        outside = base / "owned-outside"
        outside_head = repo_at(base, outside)
        with patch.dict(os.environ, env, clear=True):
            outsider = register_workspace("Owned external checkout", outside).id
        if not outside_head:
            raise AssertionError("external checkout negative must be real Git")
        refresh(database, root)
        config = config_for(workspace)
        operator = root / "queue-operator.json"
        operator.write_text(json.dumps(config))
        operator.chmod(0o600)
        python_env = env | config | {"MCP_LAB_BROKER_SOCKET": str(root / "broker.sock")}
        rust_env = {"HOME": str(base), "PATH": os.defpath, "MCP_LAB_SPIKE_DIR": str(root),
                    "MCP_LAB_SPIKE_QUEUE": "1", "MCP_LAB_STATE_DIR": str(base / "must-not-open-registry"),
                    "MCP_LAB_BROKER_SOCKET": str(base / "must-not-open-broker.sock")}
        yield base, root, database, checkout, workspace, other, outsider, head, terminal, former, python_env, rust_env


class QueueStdio(unittest.TestCase):
    def assert_refused(self, session, args, reason):
        result = call(session, QUEUE, args)
        self.assertTrue(result["isError"], result)
        self.assertNotIn("structuredContent", result)
        self.assertEqual(len(result["content"]), 1)
        self.assertIn(reason, result["content"][0]["text"])
        self.assertNotIn(PRIVATE, json.dumps(result))

    def pair(self, py, rs, args):
        results = []
        for session in (py, rs):
            start = datetime.now(timezone.utc)
            response = call(session, QUEUE, args)
            end = datetime.now(timezone.utc)
            self.assertFalse(response["isError"], response)
            value = response["structuredContent"]
            self.assertEqual(len(response["content"]), 1)
            text = response["content"][0]["text"]
            self.assertEqual(json.loads(text), value)
            self.assertNotIn(PRIVATE, text)
            if args.get("view") == "capacity":
                stamp = value["sampled_at"]
                self.assertRegex(stamp, DTO)
                self.assertLessEqual(start, datetime.fromisoformat(stamp))
                self.assertLessEqual(datetime.fromisoformat(stamp), end)
                text = text.replace(stamp, "<sampled_at>")
                value = value | {"sampled_at": "<sampled_at>"}
            results.append((value, text))
        # Text comparison includes field and array order, not just JSON shape.
        self.assertEqual(results[0], results[1])
        return results[1][0]

    @contextmanager
    def paired(self, python_env, rust_env, flags):
        with ExitStack() as stack:
            py, _ = stack.enter_context(server("core", python_env, [*CORE, *flags], stderr=subprocess.DEVNULL))
            rs, _ = stack.enter_context(server("rust", rust_env, [RUST, *flags], stderr=subprocess.DEVNULL))
            yield py, rs

    def test_four_views_all_roles_and_bounded_trusted_broker(self):
        with queue_fixture() as fixture:
            base, root, database, checkout, workspace, other, outsider, head, terminal, former, py_env, rust_env = fixture
            snapshot = root / SNAPSHOT
            with broker_fixture((os.getuid(),), socket_dir=root) as (_, service):
                for role, flags in PROFILES.items():
                    with self.subTest(role=role), self.paired(py_env, rust_env, flags) as (py, rs):
                        before = state_footprint(database, snapshot)
                        initial_broker = records(service)
                        self.assertEqual(py.list_tools()[QUEUE], rs.list_tools()[QUEUE])
                        global_view = self.pair(py, rs, {})
                        self.assertEqual(global_view["broker_capacity"]["status"], "ok")
                        self.assertEqual(global_view["counts"]["queued"], 2)
                        self.assertEqual(self.pair(py, rs, {"ignored_extra": PRIVATE}), global_view)
                        candidate_args = {"workspace_id": workspace, "limit": 1}
                        unfinished_args = {"workspace_id": workspace, "view": "unfinished", "limit": 2}
                        capacity_args = {"workspace_id": workspace, "view": "capacity"}
                        for args, key in ((candidate_args, "candidates"), (unfinished_args, "runs")):
                            first = self.pair(py, rs, args)
                            self.assertEqual(first["head_sha"], head)
                            self.assertIn(key, first)
                            rust_token = first["next_cursor"]
                            self.assertIsNotNone(rust_token)
                            # Obtain the token independently from Python, compare
                            # the exact string, then send it back to both cores.
                            python_token = call(py, QUEUE, args)["structuredContent"]["next_cursor"]
                            self.assertEqual(rust_token, python_token)
                            resumed = self.pair(py, rs, args | {"cursor": python_token})
                            self.assertNotEqual(first[key], resumed[key])
                            self.assert_refused(rs, args | {"workspace_id": other, "cursor": rust_token}, BAD_SCOPE)
                            self.assert_refused(py, args | {"workspace_id": other, "cursor": rust_token}, BAD_SCOPE)
                            self.assert_refused(rs, args | {"cursor": "not+base64"}, "invalid queue cursor")
                        cap = self.pair(py, rs, capacity_args)
                        self.assertEqual(cap["default_profile_id"], "tiny")
                        self.assertNotIn("broker", cap["unknown_sources"])
                        self.assertTrue(cap["advisory"])
                        no_queries = records(service)
                        prof = {"workspace_id": workspace}
                        py_profiles = call(py, "dev_test_profiles", prof)
                        rust_profiles = call(rs, "dev_test_profiles", prof)
                        self.assertEqual(py_profiles, rust_profiles)
                        self.assertFalse(rust_profiles["isError"])
                        listed = rust_profiles["structuredContent"]
                        self.assertEqual(listed["default_profile_id"], cap["default_profile_id"])
                        self.assertEqual([row["id"] for row in listed["profiles"]], list(cap["profile_slots"]))
                        self.assertEqual(records(service), no_queries)
                        for args, reason in [
                            ({"limit": 20.0}, "valid integer"), ({"limit": True}, "valid integer"),
                            ({"limit": "20"}, "valid integer"), ({"limit": None}, "valid integer"),
                            ({"cursor": 42}, "valid string"), ({"view": "unknown"}, "candidates"),
                            ({"limit": 19}, "cursor and limit require workspace_id"),
                            ({"view": "capacity"}, "capacity requires workspace_id"),
                            (capacity_args | {"cursor": ""}, "does not support paging"),
                        ]:
                            self.assert_refused(py, args, reason)
                            self.assert_refused(rs, args, reason)
                        self.assert_refused(rs, candidate_args | {"workspace_id": outsider}, "unknown or unavailable registered workspace")
                        self.assert_refused(rs, capacity_args | {"workspace_id": outsider}, "unknown or unavailable registered workspace")
                        self.assertEqual(records(service), no_queries)
                        self.assertEqual(state_footprint(database, snapshot), before)
                        self.assertEqual(no_queries[1:], initial_broker[1:])

                # Typed Broker variants are injected only into this otherwise
                # real, owner-private Broker's health response.
                with self.paired(py_env, rust_env, PROFILES["read_only"]) as (py, rs):
                    args = {"workspace_id": workspace, "view": "capacity"}
                    standard = service.capacity()
                    zero = standard | {"available": standard["available"] | {"workers": 0},
                                       "effective_worker_slots": 0}
                    absent = standard | {"available": {k: v for k, v in standard["available"].items() if k != "workers"}
                                         | {"pids": 0}, "effective_worker_slots": 0}
                    stale = zero | {"stale": True}
                    for reply, broker_unknown in ((standard, False), (zero, False), (absent, True), (stale, True)):
                        with patch.object(service, "capacity", return_value=reply):
                            view = self.pair(py, rs, args)
                            self.assertEqual("broker" in view["unknown_sources"], broker_unknown)
                            view = self.pair(py, rs, {})
                            self.assertEqual(view["broker_capacity"], reply)
                            if reply is not standard:
                                self.assertEqual(view["effective_worker_capacity"], 0)

                    uargs = {"workspace_id": workspace, "view": "unfinished", "limit": 2}
                    cargs = {"workspace_id": workspace, "view": "candidates", "limit": 1}
                    u = self.pair(py, rs, uargs)["next_cursor"]
                    c = self.pair(py, rs, cargs)["next_cursor"]
                    self.assert_refused(rs, uargs | {"cursor": c}, BAD_SCOPE)
                    self.assert_refused(rs, cargs | {"cursor": u}, BAD_SCOPE)
                    with patch.dict(os.environ, py_env, clear=True):
                        run_store.save(terminal)
                    refresh(database, root)
                    for session in (py, rs):
                        self.assert_refused(session, uargs | {"cursor": u}, STALE)
                    self.pair(py, rs, cargs | {"cursor": c})
                    with patch.dict(os.environ, py_env, clear=True):
                        run_store.save(former)
                    refresh(database, root)
                    for session in (py, rs):
                        self.assert_refused(session, cargs | {"cursor": c}, STALE)
                    newest = self.pair(py, rs, cargs)["next_cursor"]
                    git(base, checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "-c", "commit.gpgSign=false", "commit", "--quiet", "--allow-empty", "-m", "move synthetic HEAD")
                    for session in (py, rs):
                        self.assert_refused(session, cargs | {"cursor": newest}, BAD_SCOPE)
                    self.assertNotEqual(self.pair(py, rs, cargs)["head_sha"], head)
                events, reservations, intents = records(service)
                self.assertTrue(events)
                self.assertTrue(all(event[2] == "health" and event[-1] == "ok" for event in events))
                self.assertEqual((reservations, intents), ([], []))
                # SQLite immutable=1 would incorrectly read through this lock.
                # No reader may turn the locked snapshot into empty queue data.
                ledger = records(service)
                before = state_footprint(database, snapshot)
                with self.paired(py_env, rust_env, PROFILES["read_only"]) as (py, rs), closing(
                    sqlite3.connect(snapshot, isolation_level=None)
                ) as lock:
                    lock.execute("BEGIN EXCLUSIVE")
                    for request in ({}, {"workspace_id": workspace}, {"workspace_id": workspace, "view": "capacity"}):
                        self.assert_refused(rs, request, "state is busy")
                    self.assertEqual(records(service), ledger)
                    lock.execute("ROLLBACK")
                    self.pair(py, rs, {})
                    self.assertEqual(state_footprint(database, snapshot), before)
            self.assertFalse((base / "must-not-open-registry").exists())

    def test_unavailable_broker_and_fail_closed_fixture(self):
        with queue_fixture() as fixture:
            base, root, database, _, workspace, _, _, _, _, _, py_env, rust_env = fixture
            args = {"workspace_id": workspace, "view": "capacity"}
            with self.paired(py_env, rust_env, PROFILES["read_only"]) as (py, rs):
                self.assertIsNone(self.pair(py, rs, {})["broker_capacity"])
                self.assertIn("broker", self.pair(py, rs, args)["unknown_sources"])
                # Unrelated env socket is never used. A non-socket at the exact
                # allowed name is refused, rather than probed as another path.
                (root / "broker.sock").touch(mode=0o600)
                self.assert_refused(rs, {}, "unsafe fixture Broker endpoint")
                self.assert_refused(rs, args, "unsafe fixture Broker endpoint")
                (root / "broker.sock").unlink()
                (root / f"{SNAPSHOT}-wal").touch(mode=0o600)
                self.assert_refused(rs, {}, UNAVAILABLE)
                self.assert_refused(rs, args, UNAVAILABLE)
                (root / f"{SNAPSHOT}-wal").unlink()
                # A WAL-format header is unsafe even without WAL sidecars:
                # a readonly SQLite connection can otherwise create them.
                with closing(sqlite3.connect(root / SNAPSHOT, isolation_level=None)) as sqlite:
                    self.assertEqual(sqlite.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
                self.assertFalse((root / f"{SNAPSHOT}-wal").exists())
                self.assert_refused(rs, {}, UNAVAILABLE)
                self.assertFalse((root / f"{SNAPSHOT}-wal").exists())
                self.assertFalse((root / f"{SNAPSHOT}-shm").exists())
                refresh(database, root)
                settings = root / "queue-operator.json"
                before = settings.read_bytes()
                settings.write_text(json.dumps({"MCP_LAB_TEST_PROFILES_JSON": "not-json"}))
                self.assert_refused(rs, args, "not valid JSON")
                settings.write_bytes(before)
            inactive = {k: v for k, v in rust_env.items() if k != "MCP_LAB_SPIKE_QUEUE"}
            with server("rust", inactive, [RUST], stderr=subprocess.DEVNULL) as (rs, _):
                self.assertIn(QUEUE, rs.list_tools())
                self.assert_refused(rs, {}, DISABLED)
            only_writable = root / "only-writable"
            only_writable.mkdir(mode=0o700)
            target = only_writable / "workspace-fixture-write.sqlite3"
            shutil.copyfile(database, target)
            target.chmod(0o600)
            before = target.read_bytes()
            writable_env = rust_env | {"MCP_LAB_SPIKE_DIR": str(only_writable), "MCP_LAB_SPIKE_WRITABLE": "1"}
            with server("rust", writable_env, [RUST], stderr=subprocess.DEVNULL) as (rs, _):
                self.assert_refused(rs, {}, UNAVAILABLE)
                self.assert_refused(rs, args, UNAVAILABLE)
            self.assertEqual(list(only_writable.iterdir()), [target])
            self.assertEqual(target.read_bytes(), before)
            self.assertFalse((base / "must-not-open-registry").exists())
            if REQUIRE_PROFILE_NULL:
                # The actual sampler must supply enough disk for a Worker.
                # This lane never injects a host report just to obtain null.
                self.assertGreaterEqual(shutil.disk_usage(root).free, 640 * 1024**2)
                for role, flags in PROFILES.items():
                    with self.subTest(null_role=role), self.paired(py_env, rust_env, flags) as (py, rs):
                        capacity = self.pair(py, rs, args)
                        self.assertEqual(capacity["unknown_sources"], ["broker"])
                        self.assertIsNone(capacity["profile_slots"]["tiny"])
                # Prove stale and unknown are not just masked by exhausted
                # fixture disk: an otherwise fitting profile stays unknown for
                # stale Broker, but missing workers + zero PIDs is conclusive.
                with broker_fixture((os.getuid(),), socket_dir=root) as (_, service):
                    healthy = service.capacity()
                    stale = healthy | {"stale": True, "effective_worker_slots": 0}
                    exhausted = healthy | {
                        "available": {k: v for k, v in healthy["available"].items() if k != "workers"} | {"pids": 0},
                        "effective_worker_slots": 0,
                    }
                    with self.paired(py_env, rust_env, PROFILES["read_only"]) as (py, rs):
                        for reply, slots in ((stale, None), (exhausted, 0)):
                            with patch.object(service, "capacity", return_value=reply):
                                view = self.pair(py, rs, args)
                                self.assertEqual(view["unknown_sources"], ["broker"])
                                self.assertEqual(view["profile_slots"]["tiny"], slots)
                print("QUEUE_PROFILE_NULL actual local Report in 3 stdio profiles; stale null and missing-cap PID zero")


if __name__ == "__main__":
    if "--require-profile-null" in sys.argv:
        REQUIRE_PROFILE_NULL = True
        sys.argv.remove("--require-profile-null")
    unittest.main()
