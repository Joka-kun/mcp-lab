from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from mcp_lab.state import (
    WorkspaceResolutionError,
    get_workspace,
    list_workspaces,
    register_workspace,
    resolve_registered_workspace,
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

    def test_resolve_registered_workspace_returns_record_and_canonical_path(self):
        workspace = self.make_workspace()
        registered = register_workspace("example", workspace)
        resolved_record, resolved_path = resolve_registered_workspace(registered.id)
        self.assertEqual(resolved_record, registered)
        self.assertEqual(resolved_path, workspace.resolve())

    def test_resolve_registered_workspace_rejects_unknown_id(self):
        with self.assertRaisesRegex(WorkspaceResolutionError, "workspace is not registered"):
            resolve_registered_workspace("missing-workspace")

    def test_resolve_registered_workspace_rejects_symlink_replacement(self):
        workspace = self.make_workspace()
        registered = register_workspace("example", workspace)
        original = workspace.with_name("workspace-original")
        workspace.rename(original)
        replacement = workspace.parent / "replacement"
        replacement.mkdir()
        workspace.symlink_to(replacement, target_is_directory=True)
        with self.assertRaisesRegex(WorkspaceResolutionError, "path changed"):
            resolve_registered_workspace(registered.id)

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


if __name__ == "__main__":
    unittest.main()
