"""Offline native Beads comparison. Never open the operator's state."""
from contextlib import contextmanager, closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import unittest
from unittest.mock import patch

from catalog_parity import stdio
from check import RUST, SNAPSHOT, call_params, concurrent_reads, fixture
from mcp_lab import beads


def files(store):
    return {p.relative_to(store): sha256(p.read_bytes()).digest()
            for p in store.rglob("*") if p.is_file()}


class TaskBoundary(unittest.TestCase):
    @patch("tempfile.tempdir", "/tmp")
    def test_synthetic_writes_stay_in_registered_writable_fixture(self):
        with fixture() as env:
            root = Path(env["MCP_LAB_SPIKE_DIR"])
            with closing(sqlite3.connect(root / SNAPSHOT)) as db:
                wid, = db.execute("SELECT id FROM workspaces WHERE name='alpha'").fetchone()
            parent = root / "beads"
            parent.mkdir(mode=0o700)
            store = parent / wid
            store.mkdir(mode=0o700)
            (store / "config.yaml").write_text("issue-prefix: tst\n")
            issues = store / "issues.json"
            issues.write_text("[]")
            writable = root / "workspace-fixture-write.sqlite3"
            shutil.copyfile(root / SNAPSHOT, writable)
            writable.chmod(0o600)
            outside = Path(env["HOME"]) / "untouched"
            outside.write_text("[]")

            def create(settings, workspace):
                with stdio([RUST, "server", "run"], settings, 15) as (session, _):
                    session.initialize("fixture")
                    session.send("notifications/initialized", {})
                    return session.request("tools/call", call_params("dev_task_create", {
                        "workspace_id": workspace, "title": "test", "description": "sample",
                        "idempotency_key": "safe-test-key"}))

            self.assertTrue(create(env, wid)["isError"])
            self.assertEqual(issues.read_text(), "[]")
            env["MCP_LAB_SPIKE_WRITABLE"] = "1"
            self.assertTrue(create(env, "../other")["isError"])
            self.assertTrue(create(env, wid)["structuredContent"]["created"])
            self.assertEqual(issues.stat().st_mode & 0o777, 0o600)
            issues.unlink()
            issues.symlink_to(outside)
            self.assertTrue(create(env, wid)["isError"])
            self.assertEqual(outside.read_text(), "[]")


@unittest.skipUnless(os.environ.get("MCP_LAB_TEST_BD"), "provide the pinned Linux amd64 bd for native rehearsal")
class NativeBeads(unittest.TestCase):
    def test_native_snapshot(self):
        bd = Path(os.environ["MCP_LAB_TEST_BD"]).resolve()
        self.assertEqual(sha256(bd.read_bytes()).hexdigest(),
                         "f4c1bb234927f58cb591fe581f27187999fad378a7dca11f114cb27ded5c6d06")
        with fixture() as env:
            root = Path(env["MCP_LAB_SPIKE_DIR"])
            with closing(sqlite3.connect(root / SNAPSHOT)) as db:
                wid, = db.execute("SELECT id FROM workspaces WHERE name='alpha'").fetchone()
            store = Path(env["HOME"]) / "seed" / wid
            store.parent.mkdir(mode=0o700)
            store.mkdir(mode=0o700)
            native = root / "native"
            native.mkdir(mode=0o700)
            binary = native / "bd"
            shutil.copyfile(bd, binary)
            binary.chmod(0o500)
            sandbox = Path(env["HOME"])
            settings = beads._beads_environment(store, str(sandbox))
            settings["BD_NON_INTERACTIVE"] = "1"

            def run(*args):
                proc = subprocess.run([bd, "--sandbox", *args], env=settings, cwd=sandbox,
                                      timeout=60, capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
                return proc.stdout

            run("init", "--quiet", "--stealth", "--skip-agents", "--skip-hooks",
                "--non-interactive", "--init-if-missing", "--prefix", "tst")
            task = json.loads(run("create", "Пример", "--description", "native note", "--json"))
            blocked = json.loads(run("create", "Waiting", "--json"))
            run("dep", "add", blocked["id"], task["id"])

            @contextmanager
            def reader(*_):
                yield lambda *args: json.loads(run("--readonly", *args))

            cases = [dict(limit=0, brief=True), dict(query="native"), dict(limit=1, offset=1),
                     dict(query="--help"), dict(query="Пример")]
            with patch.object(beads, "_reader", reader):
                ready = beads.list_ready(sandbox, wid)
                self.assertEqual([row["id"] for row in ready], [task["id"]])
                expected = [beads.search_tasks(sandbox, wid, **case) for case in cases]

            (root / "beads").mkdir(mode=0o700)
            store = store.rename(root / "beads" / wid)
            before = files(store)
            env["MCP_LAB_SPIKE_BEADS"] = "1"
            with stdio([RUST, "server", "run"], env, 100) as (session, _):
                session.initialize("native-beads")
                session.send("notifications/initialized", {})

                def call(name, workspace=wid, **args):
                    return session.request("tools/call", call_params(name, dict(workspace_id=workspace, **args)))

                def rows(reply):
                    self.assertFalse(reply.get("isError"), reply)
                    return reply["structuredContent"]["result"]

                self.assertEqual(rows(call("dev_tasks")), ready)
                for case, want in zip(cases, expected, strict=True):
                    self.assertEqual(rows(call("dev_task_search", **case)), want)

                # The sealed executable cache must not serialize independent
                # native Beads invocations or share one memfd read offset.
                search_args = {"workspace_id": wid, "query": "native"}
                expected_concurrent = session.request(
                    "tools/call", call_params("dev_task_search", search_args)
                )
                self.assertFalse(expected_concurrent.get("isError"), expected_concurrent)
                latencies, elapsed = concurrent_reads(
                    session, "dev_task_search", 4, expected_concurrent,
                    arguments=search_args,
                )
                self.assertEqual(len(latencies), 4)
                self.assertGreater(elapsed, 0)
                for invalid in ("../native", "00000000-0000-0000-0000-000000000000", "alpha"):
                    self.assertTrue(call("dev_tasks", invalid)["isError"])
                self.assertTrue(call("dev_task_create", title="bad", description="bad",
                                     idempotency_key="never-write")["isError"])
                saved = store.rename(store.with_name("saved"))
                store.symlink_to(saved)
                self.assertTrue(call("dev_tasks")["isError"])
                store.unlink()
                saved.rename(store)
                binary.unlink()
                binary.write_bytes(b"not the pinned binary")
                self.assertTrue(call("dev_tasks")["isError"])
            self.assertEqual(files(store), before)


if __name__ == "__main__":
    unittest.main()
