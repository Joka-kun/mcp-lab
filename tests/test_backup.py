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

    def test_registry_restore_keeps_current_external_beads_stores(self):
        workspace = self.register()
        state = private_state_dir()
        stores = state / "beads"
        stores.mkdir(mode=0o700)
        store = stores / workspace.id
        store.mkdir(mode=0o700)
        (store / "embeddeddolt").mkdir()
        (store / "config.yaml").write_text("issue-prefix: fixture\n")
        bundle = backup.create_backup()
        task = store / "embeddeddolt" / "task"
        task.write_text("created after backup")
        inode = task.stat().st_ino

        backup.restore_backup(bundle)

        self.assertTrue(task.is_file())
        self.assertEqual(task.stat().st_ino, inode)
        self.assertEqual(task.read_text(), "created after backup")
        self.assertEqual(list_workspaces(), [workspace])

    def test_failed_beads_handoff_rolls_back_registry_and_index(self):
        workspace = self.register()
        cbm = self.root / "codebase-memory"
        cbm.mkdir()
        marker = cbm / "index"
        marker.write_text("old")
        bundle = backup.create_backup()
        marker.write_text("current")
        stores = private_state_dir() / "beads"
        stores.mkdir(mode=0o700)
        (stores / "data").write_text("live")
        migrations = private_state_dir() / "migrated"
        migrations.mkdir(mode=0o700)
        (migrations / "receipt").write_text("current")
        newer = self.root / "new"
        newer.mkdir()
        second = register_workspace("new", newer)
        rename = Path.rename

        def fail_handoff(source, target):
            if target == stores:
                raise OSError("Beads handoff failed")
            return rename(source, target)

        with patch.object(Path, "rename", fail_handoff):
            with self.assertRaisesRegex(OSError, "Beads handoff failed"):
                backup.restore_backup(bundle)
        self.assertEqual((stores / "data").read_text(), "live")
        self.assertEqual((migrations / "receipt").read_text(), "current")
        self.assertEqual(marker.read_text(), "current")
        self.assertEqual({w.id for w in list_workspaces()}, {workspace.id, second.id})

    def test_restore_rejects_linked_external_beads_root_before_swap(self):
        self.register()
        bundle = backup.create_backup()
        stores = private_state_dir() / "beads"
        stores.symlink_to(self.ws, target_is_directory=True)
        with self.assertRaises(PermissionError):
            backup.restore_backup(bundle)
        self.assertTrue(stores.is_symlink())
        self.assertFalse(list(self.root.glob("pre-restore-*")))

    def test_registry_bundle_cannot_replace_external_beads(self):
        self.register()
        bundle = backup.create_backup()
        # Empty directories have no file digest in a v1 manifest.
        (bundle / "state" / "beads").mkdir(mode=0o700)
        for operation in (backup.verify_backup, backup.restore_backup):
            with self.subTest(operation=operation.__name__), self.assertRaisesRegex(ValueError, "Beads"):
                operation(bundle)
        self.assertFalse(list(self.root.glob("pre-restore-*")))

    def test_registry_bundle_cannot_replace_live_migration_receipts(self):
        self.register()
        bundle = backup.create_backup()
        (bundle / "state" / "migrated").mkdir(mode=0o700)
        for operation in (backup.verify_backup, backup.restore_backup):
            with self.subTest(operation=operation.__name__), self.assertRaisesRegex(ValueError, "migration"):
                operation(bundle)
        self.assertFalse(list(self.root.glob("pre-restore-*")))

    def test_space_estimate_excludes_live_dolt_and_counts_native_export(self):
        self.register()
        stores = private_state_dir() / "beads"
        stores.mkdir(mode=0o700)
        with (stores / "large").open("wb") as stream:
            stream.truncate(8 << 20)
        with patch("mcp_lab.backup.shutil.disk_usage") as usage:
            usage.return_value.free = backup._DISK_HEADROOM_BYTES + (4 << 20)
            bundle = backup.create_backup()
            self.assertFalse((bundle / "state" / "beads").exists())
            export = self.root / "export"
            export.mkdir(mode=0o700)
            (stores / "large").rename(export / "large")
            with self.assertRaisesRegex(ValueError, "disk space"):
                backup.create_backup(beads_backup=export)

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

    def test_failed_registry_only_restore_preserves_live_codebase_memory(self):
        workspace = self.register("registry-only ux")
        bundle = backup.create_backup()
        cbm = private_state_dir().parent / "codebase-memory"
        cbm.mkdir()
        marker = cbm / "live-index"
        marker.write_text("must survive")
        receipt = bundle / "manifest.json"
        manifest = json.loads(receipt.read_text())
        self.assertNotIn("codebase_memory_files", manifest)
        manifest["files"]["state.sqlite3"] = "0" * 64
        receipt.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "checksums"):
            backup.restore_backup(bundle.name)
        self.assertEqual(marker.read_text(), "must survive")
        self.assertEqual([item.id for item in list_workspaces()], [workspace.id])

    def test_restore_rename_failures_leave_both_live_directories_intact(self):
        workspace = self.register("rename fault")
        state = private_state_dir()
        cbm = state.parent / "codebase-memory"
        cbm.mkdir()
        marker = cbm / "live"
        marker.write_text("before backup")
        bundle = backup.create_backup()
        marker.write_text("after backup")
        ws2 = self.root / "ws2"
        ws2.mkdir()
        newer = register_workspace("after backup", ws2)
        real_rename = Path.rename
        for phase in ("save-state", "publish-state", "save-cbm", "publish-cbm"):
            with self.subTest(phase=phase):
                def fail_rename(source, target):
                    if (
                        (phase == "save-state" and source == state)
                        or (phase == "save-cbm" and source == cbm)
                        or (phase == "publish-state" and target == state and source.name == "state")
                        or (phase == "publish-cbm" and target == cbm and source.name == "codebase-memory")
                    ):
                        raise OSError("injected rename failure")
                    return real_rename(source, target)

                with patch.object(Path, "rename", fail_rename):
                    with self.assertRaisesRegex(OSError, "injected rename failure"):
                        backup.restore_backup(bundle)
                self.assertEqual(marker.read_text(), "after backup")
                self.assertEqual({item.id for item in list_workspaces()}, {workspace.id, newer.id})

        backup.restore_backup(bundle)
        self.assertEqual(marker.read_text(), "before backup")
        self.assertEqual([item.id for item in list_workspaces()], [workspace.id])

    def test_restore_rolls_back_when_codebase_memory_fails(self):
        self.register("cbm ux")
        cbm = private_state_dir().parent / "codebase-memory"
        (cbm / "receipts").mkdir(parents=True, mode=0o700)
        bundle = backup.create_backup()
        # Corrupt the captured Codebase Memory so validation fails before
        # any live state is moved.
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
