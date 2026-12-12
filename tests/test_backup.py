"""Regression tests for the one-command backup/restore UX and delegation."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from mcp_lab import backup
from mcp_lab.state import list_workspaces, maintenance_lock, private_state_dir, register_workspace


class BackupTestCase(unittest.TestCase):
    """Fresh state root per test; backups land in <root>/backups."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="mcp-lab-backup-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state_dir = self.root / "state"
        self.ws = self.root / "ws"
        self.ws.mkdir()
        os.chmod(self.root, 0o700)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(self.state_dir)}, clear=False,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def register(self, name: str = "backup ux"):
        return register_workspace(name, self.ws)

    def test_create_uses_default_directory_and_generated_id(self):
        self.register()
        path = backup.create_backup()
        self.assertTrue(path.is_relative_to(self.root / "backups"))
        self.assertTrue(path.name.startswith(backup.BACKUP_ID_PREFIX))
        manifest = json.loads((path / "manifest.json").read_text())
        self.assertEqual(manifest["schema"], 1)
        self.assertIn("created_at", manifest)
        self.assertEqual(manifest["state_dir"], str(private_state_dir()))

    def test_list_reports_backups_newest_first(self):
        self.register()
        first = backup.create_backup()
        second = backup.create_backup()
        items = backup.list_backups()
        self.assertEqual([item["id"] for item in items], [second.name, first.name])
        self.assertEqual(
            items[0]["file_count"],
            len(json.loads((second / "manifest.json").read_text())["files"]),
        )

    def test_verify_without_argument_checks_the_newest(self):
        self.register()
        backup.create_backup()
        self.assertEqual(backup.verify_latest_backup()["schema"], 1)

    def test_restore_by_id_over_existing_state_saves_it_aside(self):
        workspace = self.register("restore ux")
        bundle = backup.create_backup()
        restored = backup.restore_backup(bundle.name)
        self.assertEqual(restored, private_state_dir())
        self.assertEqual([item.id for item in list_workspaces()], [workspace.id])
        self.assertTrue(sorted(self.root.glob("pre-restore-*")))

    def test_restore_corrupt_bundle_leaves_state_untouched(self):
        self.register("corrupt ux")
        bundle = backup.create_backup()
        (bundle / "state" / "state.sqlite3").write_bytes(b"not a database")
        before = private_state_dir()
        with self.assertRaises(ValueError):
            backup.restore_backup(bundle.name)
        self.assertTrue(before.exists())

    def test_restore_rejects_incompatible_schema_before_changing_data(self):
        self.register("schema ux")
        bundle = backup.create_backup()
        receipt = bundle / "manifest.json"
        manifest = json.loads(receipt.read_text())
        manifest["schema"] = 99
        receipt.write_text(json.dumps(manifest))
        before = private_state_dir()
        with self.assertRaisesRegex(ValueError, "schema"):
            backup.restore_backup(bundle.name)
        self.assertTrue(before.exists())

    def test_create_fails_early_without_disk_space(self):
        self.register("space ux")
        with patch("mcp_lab.backup.shutil.disk_usage") as usage:
            usage.return_value = type("Usage", (), {"free": 0})()
            with self.assertRaisesRegex(ValueError, "disk space"):
                backup.create_backup()
        self.assertEqual(backup.list_backups(), [])

    def test_backup_leaves_source_data_unmodified(self):
        self.register("immutable ux")
        database = private_state_dir() / "state.sqlite3"
        before = database.read_bytes()
        backup.create_backup()
        self.assertEqual(database.read_bytes(), before)

    def test_backup_snapshots_a_wal_database_consistently(self):
        self.register("wal ux")
        database = private_state_dir() / "state.sqlite3"
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA wal_autocheckpoint=0")
            connection.execute(
                "INSERT INTO workspaces (id, name, name_key, root_path, created_at)"
                " VALUES ('w2', 'wal', 'wal', ?, 'x')",
                (str(self.root / "ws2"),),
            )
            connection.commit()
        bundle = backup.create_backup()
        self.assertIn("state.sqlite3", backup.verify_backup(bundle)["files"])

    def test_create_reports_busy_when_the_barrier_is_held(self):
        self.register("busy ux")
        with maintenance_lock(exclusive=True):
            with patch("mcp_lab.backup._LOCK_TIMEOUT_SECONDS", 0.2):
                with self.assertRaisesRegex(RuntimeError, "busy"):
                    backup.create_backup()

    def test_restore_rolls_back_when_codebase_memory_fails(self):
        self.register("cbm ux")
        cbm = private_state_dir().parent / "codebase-memory"
        (cbm / "receipts").mkdir(parents=True, mode=0o700)
        bundle = backup.create_backup()
        # Corrupt the captured Codebase Memory so staging fails after the
        # current state was already saved aside.
        (bundle / "codebase-memory" / "receipts" / "x.json").write_text("{}")
        manifest = json.loads((bundle / "manifest.json").read_text())
        manifest["codebase_memory_files"] = {"receipts/x.json": "0" * 64}
        (bundle / "manifest.json").write_text(json.dumps(manifest))
        state = private_state_dir()
        with self.assertRaises(ValueError):
            backup.restore_backup(bundle.name)
        self.assertTrue(state.exists())


class DelegationTests(unittest.TestCase):
    def test_container_owned_state_detects_foreign_owner(self):
        from mcp_lab import deploy

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        state_root = root / "state"
        state_root.mkdir()
        (root / ".env").write_text(f"MCP_LAB_STATE_ROOT={state_root}\n")
        real_uid = os.getuid()
        with patch("mcp_lab.deploy.os.getuid", return_value=real_uid):
            self.assertFalse(deploy.container_owned_state(root))
        with patch("mcp_lab.deploy.os.getuid", return_value=real_uid + 1):
            self.assertTrue(deploy.container_owned_state(root))

    def test_delegate_state_command_uses_exec_when_running_else_run(self):
        from mcp_lab import deploy

        root = Path("/fake")
        with patch("mcp_lab.deploy.service_running", return_value=True), \
                patch("mcp_lab.deploy.compose") as compose:
            deploy.delegate_state_command(root, ["backup", "list"])
        self.assertEqual(
            compose.call_args[0][1:], ("exec", "-T", "mcp", "mcp-lab", "backup", "list"),
        )
        with patch("mcp_lab.deploy.service_running", return_value=False), \
                patch("mcp_lab.deploy.compose") as compose:
            deploy.delegate_state_command(root, ["backup", "create"])
        self.assertEqual(
            compose.call_args[0][1:], ("run", "--rm", "-T", "mcp", "backup", "create"),
        )


if __name__ == "__main__":
    unittest.main()