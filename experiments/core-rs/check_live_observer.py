"""Exercise native observation via MCP with disposable state only."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import threading
import unittest

from catalog_parity import stdio
from check import RUST, SCHEMA_VERSION, call_params, fixture


@contextmanager
def observer():
    with fixture() as env:
        base = Path(env["HOME"])
        endpoint = base / "broker.sock"
        registry = Path(env["MCP_LAB_STATE_DIR"])
        del env["MCP_LAB_SPIKE_DIR"]
        env["MCP_LAB_BROKER_SOCKET"] = str(endpoint)
        with stdio([RUST, "server", "run", "--live-read-only"], env, 15) as (session, _):
            session.initialize("observe")
            session.send("notifications/initialized", {})
            yield session, registry, endpoint


def invoke(session, name):
    return session.request("tools/call", call_params(name))["structuredContent"]


class LiveReadOnly(unittest.TestCase):
    def test_fixture_profiles_and_mode_separation(self):
        with fixture() as env:
            for profile, flags in [("full", []), ("read_only", ["--read-only"]),
                                   ("project_management", ["--project-management"])]:
                with stdio([RUST, "server", "run", *flags], env, 15) as (session, _):
                    session.initialize("fixture")
                    session.send("notifications/initialized", {})
                    status = invoke(session, "lab_status")
                    self.assertEqual(status["access_profile"], profile)
                    self.assertEqual(status["schema_version"], SCHEMA_VERSION)
                    self.assertIn("error", session.rpc("tools/call", call_params(
                        "lab_status", {"access_profile": "full"})))
            for key in ["MCP_LAB_SPIKE_DIR", "MCP_LAB_SPIKE_WRITABLE", "MCP_LAB_SPIKE_QUEUE"]:
                settings = {k: v for k, v in env.items() if k != "MCP_LAB_SPIKE_DIR"}
                settings.update({key: "1", "MCP_LAB_BROKER_SOCKET": str(Path(env["HOME"]) / "broker.sock")})
                proc = subprocess.run([RUST, "server", "run", "--live-read-only"], env=settings,
                                      input=b"", capture_output=True, timeout=5)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(b"mutually exclusive", proc.stderr)

    def test_inventory_and_health(self):
        with observer() as (session, root, endpoint), socket.socket(socket.AF_UNIX) as server:
            self.assertEqual(set(session.list_tools()), {"lab_status", "workspace_list", "project_list"})
            database = root / "state.sqlite3"
            before = database.read_bytes()
            with sqlite3.connect(database) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            server.bind(str(endpoint))
            endpoint.chmod(0o600)
            server.listen()
            server.settimeout(4)
            requests = []

            def serve():
                client, _ = server.accept()
                with client:
                    client.settimeout(3)
                    requests.append(json.loads(client.makefile("rb").readline(128)))
                    client.sendall(b'{"ok":true,"result":{"status":"ok","effective_worker_slots":0,"private":"hidden"}}\n')

            worker = threading.Thread(target=serve)
            worker.start()
            try:
                status = invoke(session, "lab_status")
            finally:
                worker.join(8)
            self.assertEqual(requests, [{"operation": "health"}])
            self.assertEqual(status["access_profile"], "read_only")
            self.assertEqual(status["broker_capacity"], {"status": "ok", "effective_worker_slots": 0})
            self.assertEqual(status["effective_worker_capacity"], 0)
            self.assertEqual(status["registered_workspace_count"], 3)
            self.assertEqual(len(invoke(session, "project_list")["result"]), 3)
            self.assertEqual(len(invoke(session, "workspace_list")["result"]), 3)
            with sqlite3.connect(database) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(database.read_bytes(), before, "live observer changed the registry")
            with sqlite3.connect(root / "state.sqlite3") as db:
                db.execute("UPDATE workspaces SET name='updated' WHERE name='alpha'")
            self.assertIn("updated", [r["name"] for r in invoke(session, "workspace_list")["result"]])

    def test_missing_broker_and_client_overrides(self):
        with observer() as (session, root, endpoint):
            self.assertIsNone(invoke(session, "lab_status")["broker_capacity"])
            for name, args in [("lab_status", {"access_profile": "full"}),
                               ("workspace_list", {"path": "/tmp"}),
                               ("workspace_unregister", {})]:
                reply = session.rpc("tools/call", call_params(name, args))
                self.assertTrue("error" in reply or reply["result"].get("isError"))
            self.assertFalse(endpoint.exists())

    def test_maintenance_restore_missing_and_symlink(self):
        with observer() as (session, root, endpoint):
            def refused():
                result = session.request("tools/call", call_params("workspace_list"))
                self.assertTrue(result["isError"])
                self.assertNotIn(str(root), str(result))
                self.assertEqual(invoke(session, "lab_status")["state_status"], "unavailable")

            lock = root.with_suffix(".maintenance.lock")
            with lock.open("rb") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                refused()
            marker = root.with_suffix(".restore-pending")
            marker.touch()
            refused()
            marker.unlink()
            db = root / "state.sqlite3"
            journal = root / "state.sqlite3-journal"
            journal.symlink_to(db)
            refused()
            journal.unlink()
            db.chmod(0o644)
            refused()
            db.chmod(0o600)
            saved = db.rename(root / "saved")
            refused()
            self.assertFalse(db.exists())
            db.symlink_to(saved)
            refused()
            db.unlink()
            saved.rename(db)
            lock.unlink()
            refused()
            self.assertFalse(lock.exists())

    def test_wrong_schema_and_wal(self):
        with observer() as (session, root, endpoint):
            db = root / "state.sqlite3"
            with sqlite3.connect(db) as conn:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION - 1}")
            self.assertEqual(invoke(session, "lab_status")["state_status"], "unavailable")
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
            self.assertEqual(invoke(session, "lab_status")["state_status"], "unavailable")
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.close()
            before = set(os.listdir(root))
            self.assertEqual(invoke(session, "lab_status")["state_status"], "unavailable")
            self.assertEqual(set(os.listdir(root)), before)


if __name__ == "__main__":
    unittest.main()
