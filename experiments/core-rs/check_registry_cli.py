"""Public operator commands and MCP observation on disposable registry data outside /tmp."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from catalog_parity import stdio
from check import CORE, RUST, SCHEMA_VERSION, call_params, fixture


@contextmanager
def registry(populated=True):
    # Existing fixtures all live under /tmp, unlike the Compose registry mount.
    with fixture(populated) as source, tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
        parent = Path(tmp)
        original = Path(source["MCP_LAB_STATE_DIR"])
        state = parent / "registry"
        shutil.copytree(original, state)
        shutil.copy(original.with_suffix(".maintenance.lock"), state.with_suffix(".maintenance.lock"))
        env = {"HOME": tmp, "MCP_LAB_STATE_DIR": str(state), "PATH": os.defpath}
        yield env, state / "state.sqlite3"


def invoke(env, *args, python=False):
    command = CORE[:-2] if python else [RUST]
    return subprocess.run([*command, *args], env=env if python else env | {"PATH": ""},
                          cwd=env["HOME"], capture_output=True, timeout=10)


def fingerprint(db):
    return {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
            for p in db.parent.iterdir() if p.is_file()}


def populate_workspaces(db, count):
    with closing(sqlite3.connect(db)) as conn:
        conn.executemany(
            "INSERT INTO workspaces(id, name, name_key, root_path, created_at) VALUES (?, ?, ?, ?, ?)",
            ((f"00000000-0000-4000-8000-{i:012x}", f'Проект "{i:04d}"', f'проект "{i:04d}"',
              f"/private/fixture/Проект {i:04d}", "2026-01-01T00:00:00+00:00") for i in range(count)),
        )
        conn.commit()


def populate_projects(db, count):
    populate_workspaces(db, count)
    with closing(sqlite3.connect(db)) as conn:
        conn.executemany(
            "INSERT INTO projects(id, name, workspace_id, repository, remote) VALUES (?, ?, ?, ?, ?)",
            ((f"project-{i:04d}", f'Проект "{i // 2:04d}"',
              f"00000000-0000-4000-8000-{i:012x}" if i % 3 != 1 else None,
              f"example/project-{i:04d}" if i % 3 else None,
              "upstream" if i % 3 == 2 else None) for i in range(count)),
        )
        conn.commit()


class RegistryCLI(unittest.TestCase):
    def compare(self, env, *args, code=0):
        oracle = invoke(env, *args, python=True)
        self.assertEqual(oracle.returncode, code, oracle.stderr)
        actual = invoke(env, *args)
        self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                         (code, oracle.stdout, oracle.stderr))
        return json.loads(actual.stdout) if not code else None

    def refused(self, env, *args):
        result = invoke(env, *(args or ("workspace", "list")))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertNotIn(env["HOME"].encode(), result.stderr)

    def test_inventory_and_project_by_exact_id(self):
        for populated in (False, True):
            with self.subTest(populated=populated), registry(populated) as (env, db):
                before = fingerprint(db)
                workspaces = self.compare(env, "workspace", "list")
                projects = self.compare(env, "project", "list")
                self.assertEqual(len(workspaces), 3 if populated else 0)
                for project in projects:
                    self.assertEqual(self.compare(env, "project", "show", project["id"]), project)
                self.compare(env, "project", "show", "missing", code=1)
                self.assertEqual(fingerprint(db), before)

    def test_workspace_store_status_read_only(self):
        with registry() as (env, db):
            workspace_id = self.compare(env, "workspace", "list")[0]["id"]
            self.assertEqual(self.compare(env, "workspace", "store-status", workspace_id),
                             {"status": "not migrated", "workspace_id": workspace_id})
            root = db.parent / "migrated"
            root.mkdir(mode=0o700)
            directory = root / workspace_id
            directory.mkdir(mode=0o700)
            receipt = directory / "receipt.json"
            value = {"schema": 1, "workspace_id": workspace_id, "status": "migrated",
                     "source": "/private/source", "nested": {"z": 2, "a": 1}}
            receipt.write_text(json.dumps(value))
            receipt.chmod(0o600)
            before = fingerprint(db)
            original = receipt.read_bytes()
            self.assertEqual(self.compare(env, "workspace", "store-status", workspace_id), value)
            self.assertEqual(receipt.read_bytes(), original)
            self.assertEqual(fingerprint(db), before)
            self.refused(env, "workspace", "store-status", "../escape")
            receipt.chmod(0o644)
            self.refused(env, "workspace", "store-status", workspace_id)
            receipt.unlink()
            receipt.symlink_to(db)
            self.refused(env, "workspace", "store-status", workspace_id)
            self.assertEqual(fingerprint(db), before)

    def test_large_workspace_output_preserves_exact_bytes_and_row_limit(self):
        with registry(False) as (env, db):
            populate_workspaces(db, 1000)
            before = fingerprint(db)
            rows = self.compare(env, "workspace", "list")
            self.assertEqual(len(rows), 1000)
            self.assertEqual(rows[0]["name"], 'Проект "0000"')
            self.assertEqual(rows[-1]["name"], 'Проект "0999"')
            self.assertEqual(fingerprint(db), before)

        with registry(False) as (env, db):
            populate_workspaces(db, 1001)
            before = fingerprint(db)
            self.refused(env, "workspace", "list")
            self.assertEqual(fingerprint(db), before)

    def test_large_project_output_preserves_exact_bytes_and_row_limit(self):
        with registry(False) as (env, db):
            populate_projects(db, 1000)
            before = fingerprint(db)
            rows = self.compare(env, "project", "list")
            self.assertEqual(len(rows), 1000)
            self.assertEqual([row["id"] for row in rows[:3]], ["project-0000", "project-0001", "project-0002"])
            for i, mode in enumerate(("local", "github", "hybrid")):
                self.assertEqual(rows[i]["mode"], mode)
                self.assertEqual(self.compare(env, "project", "show", rows[i]["id"]), rows[i])
            self.assertEqual(fingerprint(db), before)

        with registry(False) as (env, db):
            populate_projects(db, 1001)
            before = fingerprint(db)
            self.refused(env, "project", "list")
            self.assertEqual(fingerprint(db), before)

    def test_observer_and_cli_see_only_committed_generations(self):
        with registry() as (env, db), closing(sqlite3.connect(db)) as writer:
            # Standard Docker state parent is group-traversable, not group-writable.
            db.parent.parent.chmod(0o2710)
            env["MCP_LAB_BROKER_SOCKET"] = str(db.parent.parent / "run/broker.sock")
            with stdio([RUST, "server", "run", "--live-read-only"], env, 15) as (session, _):
                session.initialize("observe")
                session.send("notifications/initialized", {})

                def rows(tool):
                    return session.request("tools/call", call_params(tool))["structuredContent"]

                self.assertEqual(set(session.list_tools()), {"lab_status", "workspace_list", "project_list"})
                self.assertEqual(rows("lab_status")["registered_workspace_count"], 3)
                self.assertEqual(rows("project_list")["result"], self.compare(env, "project", "list"))
                original = self.compare(env, "workspace", "list")
                writer.execute("UPDATE workspaces SET name='updated' WHERE name='alpha'")
                observed = rows("workspace_list")["result"]
                self.assertEqual([{k: v for k, v in row.items() if k != "label"} for row in observed], original)
                with ThreadPoolExecutor(max_workers=4) as pool:
                    futures = [pool.submit(invoke, env, "workspace", "list") for _ in range(12)]
                    self.assertTrue(all(json.loads(f.result().stdout) == original for f in futures))
                writer.commit()
                self.assertIn("updated", [r["name"] for r in rows("workspace_list")["result"]])
                self.assertNotEqual(self.compare(env, "workspace", "list"), original)
            # Selecting this same directory as a fixture must still fail.
            fixture_env = {"HOME": env["HOME"], "MCP_LAB_SPIKE_DIR": str(db.parent)}
            shutil.copy(db, db.parent / "workspace-snapshot.sqlite3")
            with stdio([RUST, "server", "run", "--read-only"], fixture_env, 10) as (session, _):
                session.initialize("fixture")
                session.send("notifications/initialized", {})
                self.assertTrue(session.request("tools/call", call_params("workspace_list"))["isError"])

    def test_recent_workflow_ids_dense_tail_and_eventless_fallback(self):
        with registry(False) as (env, db), closing(sqlite3.connect(db)) as conn:
            self.assertEqual(self.compare(env, "workflow", "list"), [])
            for i in range(110):
                payload = {"workspace_id": "w", "project_id": "p", "attempts": [{"id": "private"}] * (i % 3),
                           "checkpoint": {"text": "private"}, "request": "private"}
                if i % 2:
                    payload.update(beads_task="task", spec_change="change", delivery={"pull_request": {"url": "private"}})
                conn.execute("INSERT INTO workflow_runs(id,status,payload) VALUES(?, 'verified', ?)",
                             (f"{i:032x}", json.dumps(payload)))
            conn.executemany("INSERT INTO workflow_events(run_id,status) VALUES(?, 'verified')",
                             [(f"{i:032x}",) for i in range(75)] + [("0" * 32,)] * 3000)
            conn.commit()
            before = fingerprint(db)
            for args, count in [((), 20), (("--limit", "1"), 1), (("--limit=10",), 10), (("--limit", "100"), 100)]:
                rows = self.compare(env, "workflow", "list", *args)
                self.assertEqual(len({r["id"] for r in rows}), count)
                self.assertEqual(rows[0]["id"], "0" * 32)
                self.assertNotIn("private", json.dumps(rows))
            for limit in ("0", "101", "-1"):
                self.compare(env, "workflow", "list", "--limit", limit, code=1)
            self.assertEqual(fingerprint(db), before)

    def test_no_provisioning_repairs_or_fixture_fallback(self):
        with registry() as (env, db):
            parent = db.parent.parent
            lock = db.parent.with_suffix(".maintenance.lock")
            marker = db.parent.with_suffix(".restore-pending")
            before = fingerprint(db)
            for setting in ("DIR", "WRITABLE", "QUEUE", "WORKSPACE", "BEADS"):
                self.refused(env | {"MCP_LAB_SPIKE_" + setting: "1"})
            self.refused({"HOME": env["HOME"]})
            self.refused(env | {"MCP_LAB_STATE_DIR": "registry"})
            self.refused(env, "project", "show")
            self.refused(env, "workflow", "list", "--limit", "none")
            self.refused(env, "workspace", "list", "--extra")
            self.refused(env, "workflow", "status", "private")
            self.refused(env, "project", "attach", "no")
            with lock.open("rb") as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.refused(env, "workflow", "list")
            marker.touch()
            self.refused(env, "project", "list")
            marker.unlink()
            alias = parent / "alias"
            alias.symlink_to(parent)
            self.refused(env | {"MCP_LAB_STATE_DIR": str(alias / db.parent.name)})
            db.chmod(0o644)
            self.refused(env)
            db.chmod(0o600)
            self.assertEqual(before, fingerprint(db))
            lock.unlink()
            self.refused(env)
            self.assertFalse(lock.exists())
            self.refused(env | {"MCP_LAB_STATE_DIR": str(parent / "missing")})
            self.assertFalse((parent / "missing").exists())

    def test_rejects_unsafe_files_missing_database_and_other_formats(self):
        with registry() as (env, db):
            parent = db.parent.parent
            parent.chmod(0o2770)
            self.refused(env)
            parent.chmod(0o700)
            sidecar = db.with_name("state.sqlite3-journal")
            sidecar.symlink_to(db)
            self.refused(env)
            sidecar.unlink()
            linked = db.with_name("linked")
            linked.hardlink_to(db)
            self.refused(env)
            linked.unlink()
            db.rename(linked)
            self.refused(env)
            self.assertFalse(db.exists())
            db.symlink_to(linked)
            self.refused(env)
            db.unlink()
            linked.rename(db)
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("PRAGMA user_version=9")
                self.refused(env, "project", "list")
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (9,))
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                conn.execute("PRAGMA journal_mode=WAL")
            before = fingerprint(db)
            self.refused(env, "workflow", "list")
            self.assertEqual(fingerprint(db), before)

    def test_interrupted_writer_requires_owner_recovery(self):
        with registry() as (env, db):
            original = self.compare(env, "workspace", "list")
            # Leave a real hot rollback journal, not just an empty sentinel.
            subprocess.run([sys.executable, "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size=2")
db.execute("BEGIN IMMEDIATE")
db.execute("UPDATE workspaces SET name='uncommitted'")
db.execute("CREATE TABLE scratch(data BLOB)")
db.executemany("INSERT INTO scratch VALUES(zeroblob(8192))", [()] * 25)
os._exit(0)
""", db], check=True, env=env, timeout=10)
            before = fingerprint(db)
            self.assertIn("state.sqlite3-journal", before)
            self.refused(env)
            self.assertEqual(fingerprint(db), before)
            # Only the existing owner opens read-write to roll back.
            self.assertEqual(self.compare(env, "workspace", "list"), original)
            self.assertFalse(db.with_name("state.sqlite3-journal").exists())


if __name__ == "__main__":
    unittest.main()
