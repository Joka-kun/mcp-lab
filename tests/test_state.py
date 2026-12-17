from __future__ import annotations

import os
import json
import sqlite3
import stat
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from mcp_lab.state import (
    WorkspaceDependencyError,
    WorkspaceResolutionError,
    _database,
    get_workspace,
    list_workspaces,
    preview_workspace_unregister,
    register_workspace,
    resolve_workspace,
    unregister_workspace,
    activate_component_version,
    get_component_activation,
)


class WorkspaceRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.state_dir = self.root / "state"
        self.environment = patch.dict(
            os.environ,
            {"MCP_LAB_STATE_DIR": str(self.state_dir)},
            clear=False,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def make_workspace(self, name: str = "project") -> Path:
        workspace = self.root / name
        workspace.mkdir()
        return workspace

    def insert_run(self, workspace_id: str, status: str) -> str:
        run_id = uuid.uuid4().hex
        payload = json.dumps({
            "id": run_id, "workspace_id": workspace_id,
            "status": status, "attempts": [],
        })
        with _database() as connection:
            connection.execute(
                "INSERT INTO workflow_runs (id, status, attempt_id, payload) VALUES (?, ?, NULL, ?)",
                (run_id, status, payload),
            )
        return run_id

    def test_workspace_unregister_preview_is_read_only_and_reports_missing_path(self):
        workspace_path = self.make_workspace()
        workspace = register_workspace("example", workspace_path)
        existing = preview_workspace_unregister(workspace.id)
        self.assertTrue(existing.found)
        self.assertTrue(existing.path_available)
        self.assertTrue(existing.can_unregister)

        workspace_path.rmdir()
        missing = preview_workspace_unregister(workspace.id)
        self.assertFalse(missing.path_available)
        self.assertEqual(list_workspaces(), [workspace])
        self.assertFalse(preview_workspace_unregister("missing").found)

    def test_workspace_unregister_requires_exact_confirmation_and_preserves_history_and_files(self):
        workspace_path = self.make_workspace()
        marker = workspace_path / "keep.txt"
        marker.write_text("preserve", encoding="utf-8")
        workspace = register_workspace("example", workspace_path)
        with self.assertRaisesRegex(ValueError, "does not match exactly"):
            unregister_workspace(workspace.id, "Example")
        self.assertEqual(get_workspace(workspace.id), workspace)

        from mcp_lab.run_store import save
        run_id = uuid.uuid4().hex
        save({"id": run_id, "status": "verified", "attempts": [], "workspace_id": workspace.id})
        removed = unregister_workspace(workspace.id, "example")
        self.assertEqual(removed, workspace)
        self.assertIsNone(get_workspace(workspace.id))
        self.assertEqual(marker.read_text(encoding="utf-8"), "preserve")
        with _database() as connection:
            self.assertIsNotNone(connection.execute(
                "SELECT 1 FROM workflow_runs WHERE id = ?", (run_id,),
            ).fetchone())
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM workflow_events WHERE run_id = ?", (run_id,),
            ).fetchone()[0], 1)

    def test_workspace_unregister_refuses_project_and_active_workflow_dependencies(self):
        workspace = register_workspace("example", self.make_workspace())
        with _database() as connection:
            connection.execute(
                "INSERT INTO projects (id, name, workspace_id) VALUES ('project-1', 'project', ?)",
                (workspace.id,),
            )
        preview = preview_workspace_unregister(workspace.id)
        self.assertEqual(preview.project_references, 1)
        with self.assertRaisesRegex(WorkspaceDependencyError, "projects=1"):
            unregister_workspace(workspace.id, "example")
        with _database() as connection:
            connection.execute("DELETE FROM projects WHERE id = 'project-1'")

        for status in ("queued", "running", "awaiting_candidate"):
            self.insert_run(workspace.id, status)
            preview = preview_workspace_unregister(workspace.id)
            self.assertFalse(preview.can_unregister)
            with self.assertRaises(WorkspaceDependencyError):
                unregister_workspace(workspace.id, "example")
        self.assertEqual(get_workspace(workspace.id), workspace)

    def test_concurrent_active_run_save_and_unregister_cannot_orphan_the_run(self):
        self._assert_concurrent_writer_and_unregister("save")

    def test_concurrent_enqueue_once_and_unregister_cannot_orphan_the_run(self):
        self._assert_concurrent_writer_and_unregister("enqueue_once")

    def _assert_concurrent_writer_and_unregister(self, writer):
        from mcp_lab import run_store

        workspace = register_workspace("example", self.make_workspace())
        run_id = uuid.uuid4().hex
        run = {"id": run_id, "status": "queued", "attempts": [], "workspace_id": workspace.id}
        if writer == "enqueue_once":
            run["request_key"] = "race"
        barrier = threading.Barrier(2)

        def save_run():
            barrier.wait()
            try:
                getattr(run_store, writer)(run)
                return "saved"
            except ValueError:
                return "rejected"

        def remove_workspace():
            barrier.wait()
            try:
                unregister_workspace(workspace.id, "example")
                return "removed"
            except WorkspaceDependencyError:
                return "blocked"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = {pool.submit(save_run), pool.submit(remove_workspace)}
            results = {future.result(timeout=5) for future in outcomes}
        self.assertIn(results, ({"saved", "blocked"}, {"rejected", "removed"}))
        registered = get_workspace(workspace.id)
        with _database() as connection:
            recorded = connection.execute(
                "SELECT status, payload FROM workflow_runs WHERE id = ?", (run_id,),
            ).fetchone()
        if "removed" in results:
            self.assertIsNone(recorded)
            self.assertIsNone(registered)
        else:
            self.assertIsNotNone(recorded)
            self.assertIsNotNone(registered)

    def test_enqueue_once_rejects_removed_workspace_without_receipt_or_event(self):
        from mcp_lab.run_store import enqueue_once, find_submission

        workspace = register_workspace("example", self.make_workspace())
        unregister_workspace(workspace.id, "example")
        for status in ("queued", "awaiting_candidate"):
            with self.subTest(status=status):
                run = {"id": uuid.uuid4().hex, "status": status, "attempts": [],
                       "workspace_id": workspace.id, "request_key": status}
                with self.assertRaisesRegex(ValueError, "workspace is no longer registered"):
                    enqueue_once(run)
                self.assertIsNone(find_submission(workspace.id, status))
                with _database() as connection:
                    self.assertIsNone(connection.execute(
                        "SELECT 1 FROM workflow_events WHERE run_id = ?", (run["id"],),
                    ).fetchone())

    def test_enqueue_once_blocks_unregister_and_preserves_terminal_replay(self):
        from mcp_lab.run_store import enqueue_once, save

        workspace = register_workspace("example", self.make_workspace())
        run = {"id": uuid.uuid4().hex, "status": "queued", "attempts": [],
               "workspace_id": workspace.id, "request_key": "one"}
        self.assertIsNone(enqueue_once(run))
        with self.assertRaises(WorkspaceDependencyError):
            unregister_workspace(workspace.id, "example")
        terminal = dict(run, status="verified")
        save(terminal)
        unregister_workspace(workspace.id, "example")
        self.assertEqual(enqueue_once(run), terminal)

    def test_active_run_save_requires_a_registered_workspace_id(self):
        from mcp_lab.run_store import save

        with self.assertRaisesRegex(ValueError, "requires a registered workspace ID"):
            save({"id": uuid.uuid4().hex, "status": "queued", "attempts": []})

    def test_checkout_state_defaults_locally_and_preserves_legacy_database(self):
        from mcp_lab.state import default_state_dir

        legacy = self.root / "xdg" / "mcp-lab"
        checkout = self.root / "checkout"
        local = checkout / ".state" / "registry"
        checkout.mkdir()
        with patch.dict(os.environ, {
            "MCP_LAB_ROOT": str(checkout), "XDG_STATE_HOME": str(legacy.parent),
        }):
            del os.environ["MCP_LAB_STATE_DIR"]
            self.assertEqual(default_state_dir(), local)
            legacy.mkdir(parents=True)
            (legacy / "state.sqlite3").touch()
            self.assertEqual(default_state_dir(), legacy)
            local.mkdir(parents=True, mode=0o700)
            self.assertEqual(default_state_dir(), local)
            from mcp_lab.state import maintenance_lock
            with maintenance_lock(exclusive=True):
                saved = local.with_name("saved-registry")
                local.rename(saved)
                try:
                    self.assertEqual(default_state_dir(), local)
                finally:
                    saved.rename(local)

    def test_backup_restores_registry_and_artifacts_and_rejects_corruption(self):
        from mcp_lab.backup import create_backup, restore_backup, verify_backup
        from mcp_lab.state import private_state_dir

        workspace = register_workspace("backup proof", self.root)
        state = private_state_dir()
        runs = state / "runs"
        runs.mkdir(mode=0o700)
        artifact = runs / "proof.txt"
        artifact.touch(mode=0o600)
        artifact.write_text("verified patch")
        beads = self.root / "beads-export"
        beads.mkdir(mode=0o700)
        (beads / "fixture").write_text("Beads export")
        bundle = create_backup(self.root / "backup", beads_backup=beads)
        self.assertIn("fixture", verify_backup(bundle)["beads_files"])
        bundled_beads = bundle / "beads" / "fixture"
        bundled_beads.write_text("corrupted")
        with self.assertRaisesRegex(ValueError, "Beads backup file checksums"):
            verify_backup(bundle)
        bundled_beads.write_text("Beads export")
        # A corrupt bundle artifact is rejected before the live state changes,
        # and the saved state is moved back so the original data survives.
        backup_artifact = bundle / "state" / "runs" / artifact.name
        backup_artifact.write_text("damaged patch")
        with self.assertRaisesRegex(ValueError, "checksums"):
            restore_backup(bundle)
        self.assertTrue(state.exists())
        self.assertEqual(list_workspaces(), [workspace])
        self.assertEqual(artifact.read_text(), "verified patch")
        # A good bundle restores over the live state and saves it aside.
        backup_artifact.write_text("verified patch")
        restore_backup(bundle)
        self.assertEqual(list_workspaces(), [workspace])
        self.assertEqual(artifact.read_text(), "verified patch")
        self.assertTrue(sorted(self.root.glob("pre-restore-*")))

    def test_backup_captures_codebase_memory_state_and_restores_it(self):
        from mcp_lab.backup import create_backup, restore_backup, verify_backup
        from mcp_lab.state import private_state_dir

        register_workspace("cbm backup", self.root)
        state = private_state_dir()
        cbm = state.parent / "codebase-memory"
        cbm.mkdir(mode=0o700)
        receipts = cbm / "receipts"
        receipts.mkdir(mode=0o700)
        receipt = receipts / "mcp-lab-x.json"
        receipt.touch(mode=0o600)
        receipt.write_text('{"git_head_sha": "abc"}')
        runtime = cbm / "runtime"
        runtime.mkdir(mode=0o700)
        (runtime / "stale.lock").touch(mode=0o600)
        cache = cbm / "cache"
        cache.mkdir(mode=0o700)
        loose = cache / "_config.db"
        loose.touch(mode=0o644)
        loose.write_text("db")

        bundle = create_backup(self.root / "cbm-backup")
        manifest = verify_backup(bundle)
        self.assertIn("codebase_memory_files", manifest)
        self.assertIn("receipts/mcp-lab-x.json", manifest["codebase_memory_files"])
        self.assertIn("cache/_config.db", manifest["codebase_memory_files"])
        # The transient runtime locks are not part of the durable backup.
        self.assertNotIn("runtime/stale.lock", manifest["codebase_memory_files"])

        state.rename(self.root / "state-rollback")
        cbm.rename(self.root / "cbm-rollback")
        restore_backup(bundle)
        self.assertEqual(
            (cbm / "receipts" / "mcp-lab-x.json").read_text(), '{"git_head_sha": "abc"}'
        )
        self.assertFalse((cbm / "runtime").exists())

    def test_managed_beads_backup_and_restore_round_trip(self):
        from types import SimpleNamespace

        from mcp_lab import backup

        workspace_path = self.make_workspace("managed-beads-workspace")
        store = workspace_path / ".beads"
        (store / "embeddeddolt").mkdir(parents=True)
        (store / "config.yaml").write_text("issue-prefix: managed\\n", encoding="utf-8")
        workspace = register_workspace("managed backup", workspace_path)

        project_root = self.root / "mcp-lab"
        project_root.mkdir()
        native_backup = self.root / "native-beads-backup"
        native_backup.mkdir(mode=0o700)
        payload = native_backup / "dolt-table"
        payload.touch(mode=0o600)
        payload.write_text("native Beads snapshot", encoding="utf-8")
        destination = self.root / "managed-bundle"
        calls = []

        def run_native(argv, *, cwd, environment, **kwargs):
            calls.append({
                "argv": list(argv),
                "cwd": cwd,
                "beads_dir": environment["BEADS_DIR"],
            })
            if "status" in argv:
                stdout = json.dumps({"dolt": {"backup_url": native_backup.resolve().as_uri()}})
            elif "sync" in argv:
                stdout = json.dumps({"synced": True})
            else:
                stdout = "{}"
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

        with (
            patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
            patch("mcp_lab.backup.run_bounded_process", side_effect=run_native),
        ):
            bundle = backup.create_backup(
                destination,
                managed_beads=(project_root, workspace.id, native_backup),
            )
            manifest = backup.verify_backup(bundle)
            self.assertEqual(
                manifest["beads_workspace"],
                {"id": workspace.id, "path": str(workspace_path)},
            )
            self.assertIn("dolt-table", manifest["beads_files"])

            with patch("mcp_lab.beads.ensure_workspace_store", return_value=store) as ensure:
                backup.restore_beads(bundle, project_root=project_root, workspace_id=workspace.id)

        ensure.assert_called_once_with(project_root, workspace.id)
        self.assertEqual([call["argv"][3] for call in calls], ["status", "sync", "restore"])
        self.assertTrue(all(call["cwd"] == workspace_path for call in calls))
        self.assertTrue(all(call["beads_dir"] == str(store) for call in calls))
        self.assertEqual(calls[-1]["argv"][5], "--force")
        self.assertEqual(calls[-1]["argv"][4].rsplit("/", 1)[-1], "beads")

    def test_maintenance_barrier_blocks_registry_operations_across_processes(self):
        import subprocess
        import sys

        from mcp_lab.state import maintenance_lock

        script = """
from mcp_lab.state import maintenance_lock
with maintenance_lock(exclusive=True):
    print("locked", flush=True)
    input()
"""
        child = subprocess.Popen(
            [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        )
        try:
            self.assertEqual(child.stdout.readline().strip(), "locked")
            with self.assertRaisesRegex(RuntimeError, "busy"):
                list_workspaces()
        finally:
            child.kill()
            child.communicate(timeout=5)
        self.assertEqual(list_workspaces(), [])
        with maintenance_lock(exclusive=True):
            pass


    def test_maintenance_barrier_survives_registry_rename(self):
        import subprocess
        import sys

        from mcp_lab.state import maintenance_lock

        list_workspaces()
        saved = self.root / "saved-registry"
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        with maintenance_lock(exclusive=True):
            self.state_dir.rename(saved)
            try:
                child = subprocess.run(
                    [sys.executable, "-c", "from mcp_lab.state import list_workspaces; list_workspaces()"],
                    capture_output=True, text=True, env=env, timeout=10,
                )
                self.assertNotEqual(child.returncode, 0)
                self.assertIn("busy", child.stderr)
                self.assertFalse(self.state_dir.exists())
            finally:
                saved.rename(self.state_dir)
        self.assertEqual(list_workspaces(), [])

    def test_nested_shared_state_access_under_the_exclusive_barrier_succeeds(self):
        # Regression: a nested shared request on another descriptor used to
        # self-conflict with the exclusive hold and report a misleading busy
        # state (the backup barrier around a component-activation read).
        from mcp_lab.state import maintenance_lock
        with maintenance_lock(exclusive=True):
            with maintenance_lock():
                pass
            with maintenance_lock():
                pass
        # The hold registry is cleaned up: independent acquisitions still work.
        with maintenance_lock():
            pass
        with maintenance_lock(exclusive=True):
            pass

    def test_a_shared_request_from_another_thread_still_respects_the_hold(self):
        # Reentrancy is per thread: another thread never inherits the hold.
        import threading
        from mcp_lab.state import maintenance_lock
        outcome: dict[str, str] = {}

        def reader():
            try:
                with maintenance_lock():
                    outcome["ok"] = "true"
            except RuntimeError as exc:
                outcome["error"] = str(exc)

        with maintenance_lock(exclusive=True):
            thread = threading.Thread(target=reader)
            thread.start()
            thread.join(timeout=5)
        self.assertIn("error", outcome)
        self.assertIn("busy", outcome["error"])

    def test_a_nested_exclusive_request_still_requires_the_real_lock(self):
        # Only nested shared requests are served from the hold registry; an
        # exclusive request keeps the cross-process flock semantics.
        from mcp_lab.state import maintenance_lock
        with maintenance_lock():
            with self.assertRaisesRegex(RuntimeError, "busy"):
                with maintenance_lock(exclusive=True):
                    pass

    def test_register_and_list_store_canonical_workspace_metadata(self):
        workspace = self.make_workspace()
        registered = register_workspace("  example  ", workspace)
        listed = list_workspaces()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0], registered)
        self.assertEqual(registered.name, "example")
        self.assertEqual(registered.path, str(workspace.resolve()))
        self.assertTrue(registered.id)
        self.assertTrue(registered.created_at)

    def test_get_workspace_looks_up_one_registered_id(self):
        workspace = self.make_workspace()
        registered = register_workspace("example", workspace)
        self.assertEqual(get_workspace(registered.id), registered)
        self.assertIsNone(get_workspace("missing-workspace"))
        with self.assertRaisesRegex(ValueError, "non-empty"):
            get_workspace(" ")

    def test_resolve_workspace_returns_registered_canonical_root(self):
        workspace = self.make_workspace()
        registered = register_workspace("example", workspace)
        record, resolved = resolve_workspace(registered.id)
        self.assertEqual(record, registered)
        self.assertEqual(resolved, workspace.resolve())

    def test_resolve_workspace_rejects_unregistered_id(self):
        with self.assertRaisesRegex(WorkspaceResolutionError, "not registered"):
            resolve_workspace("missing-workspace")

    def test_resolve_workspace_rejects_root_replaced_by_symlink(self):
        workspace = self.make_workspace()
        registered = register_workspace("example", workspace)
        moved = self.root / "project-original"
        workspace.rename(moved)
        workspace.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(WorkspaceResolutionError, "path changed"):
            resolve_workspace(registered.id)

    def test_register_is_idempotent_for_same_name_and_path(self):
        workspace = self.make_workspace()
        first = register_workspace("example", workspace)
        second = register_workspace("example", workspace)
        self.assertEqual(first, second)
        self.assertEqual(len(list_workspaces()), 1)

    def test_duplicate_name_is_rejected_with_unicode_casefold(self):
        first = self.make_workspace("first")
        second = self.make_workspace("second")
        register_workspace("Straße", first)
        with self.assertRaisesRegex(ValueError, "name is already in use"):
            register_workspace("STRASSE", second)

    def test_duplicate_path_under_another_name_is_rejected(self):
        workspace = self.make_workspace()
        register_workspace("example", workspace)
        with self.assertRaisesRegex(ValueError, "already registered"):
            register_workspace("renamed", workspace)

    def test_relative_paths_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "must be absolute"):
            register_workspace("example", "relative/path")

    def test_missing_and_non_directory_paths_are_rejected(self):
        missing = self.root / "missing"
        file_path = self.root / "file.txt"
        file_path.write_text("not a workspace", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "must exist"):
            register_workspace("missing", missing)
        with self.assertRaisesRegex(ValueError, "existing directory"):
            register_workspace("file", file_path)

    def test_filesystem_root_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "filesystem root"):
            register_workspace("root", Path("/"))

    def test_state_and_database_permissions_are_owner_only(self):
        workspace = self.make_workspace()
        register_workspace("example", workspace)
        database = self.state_dir / "state.sqlite3"
        self.assertEqual(stat.S_IMODE(self.state_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(database.stat().st_mode), 0o600)

    def test_insecure_existing_state_directory_is_rejected(self):
        self.state_dir.mkdir(mode=0o755)
        self.state_dir.chmod(0o755)
        with self.assertRaisesRegex(PermissionError, "owner-only"):
            list_workspaces()

    def test_symlinked_state_directory_is_rejected(self):
        target = self.root / "state-target"
        target.mkdir(mode=0o700)
        self.state_dir.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(PermissionError, "must not be a symbolic link"):
            list_workspaces()

    def test_symlinked_database_is_rejected(self):
        self.state_dir.mkdir(mode=0o700)
        outside = self.root / "outside.sqlite3"
        outside.touch(mode=0o600)
        (self.state_dir / "state.sqlite3").symlink_to(outside)
        with self.assertRaisesRegex(PermissionError, "database must not be a symbolic link"):
            list_workspaces()

    def test_unsupported_schema_version_fails_closed(self):
        list_workspaces()
        database = self.state_dir / "state.sqlite3"
        connection = sqlite3.connect(database)
        try:
            connection.execute("PRAGMA user_version = 99")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(RuntimeError, "unsupported MCP Lab state schema"):
            list_workspaces()

    def test_symlink_workspace_is_stored_as_its_canonical_target(self):
        target = self.make_workspace("target")
        link = self.root / "linked-project"
        link.symlink_to(target, target_is_directory=True)
        registered = register_workspace("example", link)
        self.assertEqual(registered.path, str(target.resolve()))

    def test_concurrent_registration_uses_serialized_sqlite_transactions(self):
        workspaces = [self.make_workspace(f"project-{index}") for index in range(6)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda item: register_workspace(item.name, item), workspaces))
        self.assertEqual(len({item.id for item in results}), 6)
        self.assertEqual(len(list_workspaces()), 6)

    def test_component_activation_is_atomic_and_retains_previous_identity(self):
        root = self.make_workspace("mcp-lab")
        activate_component_version(root, "beads", "1.3.4", "a" * 64)
        activate_component_version(root, "beads", "1.3.5", "b" * 64)
        with self.assertRaisesRegex(RuntimeError, "changed concurrently"):
            activate_component_version(
                root, "beads", "1.3.6", "c" * 64, expected_active=("1.3.4", "a" * 64)
            )
        self.assertEqual(
            get_component_activation(root, "beads"),
            {
                "active_version": "1.3.5",
                "active_artifact_sha256": "b" * 64,
                "previous_version": "1.3.4",
                "previous_artifact_sha256": "a" * 64,
            },
        )

    def test_schema_four_migrates_component_activation_table(self):
        self.state_dir.mkdir(mode=0o700)
        database = self.state_dir / "state.sqlite3"
        connection = sqlite3.connect(database)
        connection.execute("PRAGMA user_version = 4")
        connection.commit()
        connection.close()
        database.chmod(0o600)
        root = self.make_workspace("mcp-lab")
        self.assertIsNone(get_component_activation(root, "beads"))
        connection = sqlite3.connect(database)
        try:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 12)
            self.assertTrue(
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='component_activations'"
                ).fetchone()
            )
            self.assertTrue(
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='infrastructure_events'"
                ).fetchone()
            )
        finally:
            connection.close()

    def test_schema_one_and_two_migrate_to_infrastructure_state(self):
        for version in (1, 2):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as temporary:
                state = Path(temporary) / "state"
                state.mkdir(mode=0o700)
                database = state / "state.sqlite3"
                with sqlite3.connect(database) as connection:
                    connection.execute(
                        """CREATE TABLE workspaces (
                               id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
                               root_path TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
                           )"""
                    )
                    if version == 2:
                        connection.execute(
                            """CREATE TABLE projects (
                                   id TEXT PRIMARY KEY, name TEXT NOT NULL,
                                   workspace_id TEXT UNIQUE REFERENCES workspaces(id),
                                   repository TEXT UNIQUE, remote TEXT,
                                   CHECK (workspace_id IS NOT NULL OR repository IS NOT NULL),
                                   CHECK ((remote IS NOT NULL) = (workspace_id IS NOT NULL AND repository IS NOT NULL))
                               )"""
                        )
                    connection.execute(f"PRAGMA user_version = {version}")
                database.chmod(0o600)
                with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
                    self.assertEqual(list_workspaces(), [])
                with sqlite3.connect(database) as connection:
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 12)
                    self.assertTrue(
                        connection.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='infrastructure_targets'"
                        ).fetchone()
                    )

    def test_infrastructure_schema_has_append_only_audit_events(self):
        from mcp_lab.state import private_state_dir

        # Schema creation is lazy and does not require infrastructure targets.
        list_workspaces()
        with sqlite3.connect(private_state_dir() / "state.sqlite3") as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'infrastructure_%'"
                )
            }
            self.assertEqual(
                tables,
                {
                    "infrastructure_targets",
                    "infrastructure_plans",
                    "infrastructure_runs",
                    "infrastructure_leases",
                    "infrastructure_events",
                },
            )
            connection.execute(
                """INSERT INTO infrastructure_targets (
                       id, name, name_key, provider, endpoint, privilege_level, enabled,
                       capabilities_json, created_at, updated_at
                   ) VALUES ('target', 'target', 'target', 'docker', 'local', 'unknown', 1, '[]', 'now', 'now')"""
            )
            connection.execute(
                """INSERT INTO infrastructure_plans (
                       id, target_id, operation_id, arguments_json, arguments_sha256,
                       risk, status, idempotency_key, expires_at, created_at, updated_at
                   ) VALUES ('plan', 'target', 'docker.inventory', '{}', ?, 'read-only',
                             'planned', 'key', 'later', 'now', 'now')""",
                ("a" * 64,),
            )
            connection.execute(
                """INSERT INTO infrastructure_events (
                       plan_id, actor, channel, event_type, details_json, recorded_at
                   ) VALUES ('plan', 'operator', 'mcp', 'planned', '{}', 'now')"""
            )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("UPDATE infrastructure_events SET event_type = 'changed'")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                connection.execute("DELETE FROM infrastructure_events")

    def test_schema_five_migrates_infrastructure_tables(self):
        from mcp_lab.state import private_state_dir

        list_workspaces()
        database = private_state_dir() / "state.sqlite3"
        with sqlite3.connect(database) as connection:
            connection.execute("DROP TRIGGER infrastructure_events_no_update")
            connection.execute("DROP TRIGGER infrastructure_events_no_delete")
            for table in (
                "compose_projects",
                "infrastructure_events", "infrastructure_leases", "infrastructure_runs",
                "infrastructure_plans", "infrastructure_targets",
            ):
                connection.execute(f"DROP TABLE {table}")
            connection.execute("PRAGMA user_version = 5")
        self.assertEqual(list_workspaces(), [])
        with sqlite3.connect(database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 12)
            self.assertTrue(
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='infrastructure_targets'"
                ).fetchone()
            )

    def test_schema_eleven_replaces_verified_event_index_with_run_lookup(self):
        self.state_dir.mkdir(mode=0o700)
        database = self.state_dir / "state.sqlite3"
        with sqlite3.connect(database) as connection:
            connection.execute(
                """CREATE TABLE workflow_events (
                    sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL, status TEXT NOT NULL,
                    attempt_id TEXT, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            connection.execute("CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence)")
            connection.execute(
                "CREATE INDEX workflow_events_verified ON workflow_events(status) WHERE status='verified'"
            )
            connection.executemany(
                "INSERT INTO workflow_events(run_id, status) VALUES (?, ?)",
                [
                    (f"run-{index % 100}", "verified" if index % 10 == 0 else "failed")
                    for index in range(1000)
                ],
            )
            connection.execute("PRAGMA user_version = 11")
            connection.execute("ANALYZE")
        database.chmod(0o600)

        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state_dir)}):
            from mcp_lab.state import _open_database

            migrated = _open_database()
            migrated.close()

        with sqlite3.connect(database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 12)
            indexes = {
                row[1]: row[4]
                for row in connection.execute("PRAGMA index_list(workflow_events)")
            }
            self.assertNotIn("workflow_events_verified", indexes)
            self.assertEqual(indexes["workflow_events_verified_run"], 1)
            connection.execute("ANALYZE workflow_events")
            plan = connection.execute(
                """EXPLAIN QUERY PLAN
                   SELECT 1 FROM workflow_events v
                   WHERE v.run_id=? AND v.status='verified' LIMIT 1""",
                ("run-1",),
            ).fetchall()
            details = " ".join(row[3] for row in plan)
            self.assertIn("workflow_events_verified_run", details)
            self.assertIn("run_id=?", details)

    def test_schema_nine_indexes_existing_runs_without_changing_queue_history(self):
        from mcp_lab.run_store import save, unfinished_page

        workspace = register_workspace("example", self.make_workspace())
        run = {"id": uuid.uuid4().hex, "workspace_id": workspace.id, "beads_task": "task-1",
               "status": "queued", "attempts": []}
        save(run)
        save({**run, "status": "running"})
        with _database() as db:
            db.execute("DROP INDEX workflow_runs_workspace")
            db.execute("DROP INDEX workflow_events_run")
            db.execute("PRAGMA user_version = 9")

        sequence, rows = unfinished_page(workspace.id, None, 0, 10)
        self.assertEqual(sequence, 2)
        self.assertEqual([(row["id"], row["status"]) for row in rows], [(run["id"], "running")])
        with _database() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 12)
            indexes = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            self.assertTrue({"workflow_runs_workspace", "workflow_events_run"} <= indexes)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workflow_events").fetchone()[0], 2)

    def test_schema_six_migrates_target_operation_allowlists(self):
        self.state_dir.mkdir(mode=0o700)
        database = self.state_dir / "state.sqlite3"
        with sqlite3.connect(database) as connection:
            connection.execute(
                """CREATE TABLE infrastructure_targets (
                       id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
                       provider TEXT NOT NULL, endpoint TEXT NOT NULL, host_key_sha256 TEXT,
                       credential_ref TEXT, privilege_level TEXT NOT NULL, enabled INTEGER NOT NULL,
                       capabilities_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                   )"""
            )
            connection.execute("CREATE TABLE infrastructure_plans (id TEXT PRIMARY KEY)")
            connection.execute("PRAGMA user_version = 6")
        database.chmod(0o600)
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state_dir)}):
            from mcp_lab.state import _open_database

            migrated = _open_database()
            migrated.close()
        with sqlite3.connect(database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 12)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(infrastructure_targets)")}
            self.assertIn("allowed_operations_json", columns)
            self.assertIn("rootful_accepted", columns)
            plan_columns = {row[1] for row in connection.execute("PRAGMA table_info(infrastructure_plans)")}
            self.assertIn("resource_key", plan_columns)


class MaintenanceBarrierTests(unittest.TestCase):
    """A busy maintenance barrier is a retryable condition, not a lost operation."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="mcp-lab-barrier-")
        self.addCleanup(temporary.cleanup)
        state = Path(temporary.name)
        os.chmod(state, 0o700)
        self.enterContext(patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}, clear=False))

    def test_busy_barrier_raises_state_busy(self) -> None:
        import fcntl

        from mcp_lab.state import StateBusy, private_state_dir

        state_dir = private_state_dir()
        descriptor = os.open(
            str(state_dir.with_name(state_dir.name + ".maintenance.lock")),
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600,
        )
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            with self.assertRaises(StateBusy) as raised:
                private_state_dir()
            with self.assertRaises(StateBusy):
                with _database():
                    pass
            # Callers that only catch RuntimeError keep working unchanged.
            self.assertIsInstance(raised.exception, RuntimeError)
            self.assertIn("busy with maintenance", str(raised.exception))
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

if __name__ == "__main__":
    unittest.main()
