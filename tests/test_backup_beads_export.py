"""Multi-workspace native Beads export through backup create and restore-beads.

Only the native process boundary is stubbed: the export must refuse a store whose
backup remote is not the private export subdirectory, confirm sync for every
registered workspace, and restore exactly one store from the bundle.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp_lab import backup
from mcp_lab.state import private_state_dir, register_workspace


class BeadsExportTests(unittest.TestCase):
    """One owner-only temp root per test; the state directory lives inside it."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="mcp-lab-export-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        os.chmod(self.root, 0o700)
        self.state = self.root / "state"
        self.enterContext(patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)}, clear=False))
        self.project = self.root / "checkout"
        self.project.mkdir()
        self.export = self.root / "export"
        self.export.mkdir(mode=0o700)
        self.calls: list[dict] = []
        self.restore_seen: list[dict] = []

    def workspace_with_store(self, name: str) -> tuple[str, Path]:
        workspace_root = self.root / f"ws-{name}"
        workspace_root.mkdir()
        workspace = register_workspace(name, workspace_root)
        beads_parent = private_state_dir() / "beads"
        beads_parent.mkdir(mode=0o700, exist_ok=True)
        store = beads_parent / workspace.id
        store.mkdir(mode=0o700)
        (store / "embeddeddolt").mkdir()
        (store / "config.yaml").write_text(f"issue-prefix: {name}\n", encoding="utf-8")
        return workspace.id, workspace_root

    def native(self, *, remote_ids: set[str] | None = None, synced: bool = True):
        def run(argv, *, cwd, environment, **kwargs):
            store = Path(environment["BEADS_DIR"])
            workspace_id = store.name
            self.calls.append({"argv": list(argv), "cwd": cwd, "beads_dir": str(store)})
            if "status" in argv:
                configured = remote_ids is None or workspace_id in remote_ids
                uri = (self.export / workspace_id).as_uri() if configured else "file:///elsewhere"
                stdout = json.dumps({"dolt": {"backup_url": uri}})
            elif "sync" in argv:
                destination = self.export / workspace_id
                destination.mkdir(mode=0o700, exist_ok=True)
                (destination / "tasks.dolt").write_text(f"snapshot of {workspace_id}\n", encoding="utf-8")
                stdout = json.dumps({"synced": synced})
            elif "restore" in argv:
                staged = Path(argv[4])
                self.restore_seen.append({
                    "staged": str(staged),
                    "entries": sorted(entry.name for entry in staged.iterdir()),
                    "payload": staged.joinpath("tasks.dolt").read_text(),
                })
                stdout = "{}"
            else:
                stdout = "{}"
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

        return run

    def create(self, *, remote_ids: set[str] | None = None, synced: bool = True) -> Path:
        with (
            patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
            patch(
                "mcp_lab.backup.run_bounded_process",
                side_effect=self.native(remote_ids=remote_ids, synced=synced),
            ),
        ):
            return backup.create_backup(beads_export=(self.project, self.export))

    def test_export_captures_every_registered_store(self) -> None:
        first, first_root = self.workspace_with_store("alpha")
        second, second_root = self.workspace_with_store("beta")
        bundle = self.create()

        manifest = backup.verify_backup(bundle)
        self.assertEqual(
            manifest["beads_stores"],
            {
                first: {"id": first, "path": str(first_root), "backup_uri": (self.export / first).as_uri()},
                second: {"id": second, "path": str(second_root), "backup_uri": (self.export / second).as_uri()},
            },
        )
        self.assertEqual(manifest["beads_export_skipped"], [])
        self.assertIn(f"{first}/tasks.dolt", manifest["beads_files"])
        self.assertIn(f"{second}/tasks.dolt", manifest["beads_files"])
        self.assertNotIn("state.sqlite3", manifest["beads_files"])
        self.assertEqual(
            (bundle / "beads" / first / "tasks.dolt").read_text(), f"snapshot of {first}\n",
        )
        self.assertEqual([call["argv"][3] for call in self.calls], ["status", "sync"] * 2)
        self.assertTrue(all(call["argv"][1:3] == ["--sandbox", "backup"] for call in self.calls))

        listed = backup.list_backups()[0]
        self.assertEqual(listed["beads_stores"], 2)
        self.assertEqual(listed["beads_export_skipped"], 0)
        # The live stores stay where they are; only the export travelled into the bundle.
        self.assertTrue((self.state / "beads" / first / "config.yaml").is_file())
        self.assertFalse((bundle / "state" / "beads").exists())

    def test_export_reports_workspaces_without_an_initialized_store(self) -> None:
        ready, _ = self.workspace_with_store("ready")
        empty_root = self.root / "ws-no-store"
        empty_root.mkdir()
        idle = register_workspace("idle", empty_root)

        manifest = json.loads((self.create() / "manifest.json").read_text())
        self.assertEqual(sorted(manifest["beads_stores"]), [ready])
        self.assertEqual(
            manifest["beads_export_skipped"],
            [{"id": idle.id, "name": "idle", "store": str(self.state / "beads" / idle.id)}],
        )

    def test_export_refuses_a_store_without_its_private_backup_remote(self) -> None:
        ready, _ = self.workspace_with_store("ready")
        unconfigured, _ = self.workspace_with_store("unconfigured")

        with self.assertRaisesRegex(
            ValueError, f"must point at {(self.export / unconfigured).as_uri()}",
        ):
            self.create(remote_ids={ready})
        self.assertEqual(backup.list_backups(), [])
        # MCP Lab creates the private export subdirectory, but never writes a snapshot
        # for a store whose native remote does not match it.
        self.assertEqual(list((self.export / unconfigured).iterdir()), [])

    def test_export_refuses_an_unconfirmed_sync(self) -> None:
        self.workspace_with_store("alpha")
        with self.assertRaisesRegex(ValueError, "did not confirm backup sync"):
            self.create(synced=False)
        self.assertEqual(backup.list_backups(), [])

    def test_export_requires_at_least_one_initialized_store(self) -> None:
        root = self.root / "ws-empty"
        root.mkdir()
        register_workspace("empty", root)
        with self.assertRaisesRegex(ValueError, "no registered workspace has an initialized Beads store"):
            self.create()

    def test_beads_sources_are_mutually_exclusive(self) -> None:
        self.workspace_with_store("alpha")
        with self.assertRaisesRegex(ValueError, "choose one Beads source"):
            backup.create_backup(beads_export=(self.project, self.export), beads_backup=self.export)

    def test_export_root_stays_outside_state_and_workspaces(self) -> None:
        self.workspace_with_store("alpha")
        inside_state = self.state / "export"
        inside_state.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, "outside the active state directory"):
            backup.create_backup(beads_export=(self.project, inside_state))
        inside_workspace = self.root / "ws-alpha" / "export"
        inside_workspace.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, "outside every registered workspace"):
            backup.create_backup(beads_export=(self.project, inside_workspace))

    def test_bundle_layout_must_match_the_recorded_stores(self) -> None:
        self.workspace_with_store("alpha")
        bundle = self.create()
        (bundle / "beads" / "intruder").mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, "does not match the recorded workspace stores"):
            backup.verify_backup(bundle)

    def test_restore_beads_uses_only_the_selected_workspace_export(self) -> None:
        first, _ = self.workspace_with_store("alpha")
        second, _ = self.workspace_with_store("beta")
        bundle = self.create()
        self.calls.clear()

        with (
            patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
            patch("mcp_lab.backup.run_bounded_process", side_effect=self.native()),
            patch(
                "mcp_lab.beads.ensure_workspace_store",
                return_value=self.state / "beads" / first,
            ) as ensure,
        ):
            backup.restore_beads(bundle, project_root=self.project, workspace_id=first)

        ensure.assert_called_once_with(self.project, first)
        self.assertEqual(len(self.calls), 1)
        restore = self.calls[0]
        self.assertEqual(restore["argv"][3], "restore")
        self.assertEqual(restore["argv"][-1], "--force")
        self.assertEqual(restore["beads_dir"], str(self.state / "beads" / first))
        # The staged copy disappears with the temporary directory, so the native
        # call records what was handed to restore.
        self.assertEqual(len(self.restore_seen), 1)
        captured = self.restore_seen[0]
        self.assertEqual(Path(captured["staged"]).name, "beads")
        self.assertEqual(captured["entries"], ["tasks.dolt"])
        self.assertEqual(captured["payload"], f"snapshot of {first}\n")

    def test_export_root_may_not_overlap_the_bundle(self) -> None:
        self.workspace_with_store("alpha")
        with self.assertRaisesRegex(ValueError, "keep the Beads export and the bundle in separate directories"):
            backup.create_backup(
                self.export / "bundle",
                beads_export=(self.project, self.export),
            )
        self.assertEqual(backup.list_backups(), [])

    def test_restore_beads_targets_a_migrated_private_store(self) -> None:
        from mcp_lab.beads import workspace_store_path
        from mcp_lab.store_migration import migrate, preview

        workspace_root = self.root / "ws-migrated"
        workspace_root.mkdir()
        workspace = register_workspace("migrated", workspace_root)
        legacy = workspace_root / ".beads"
        (legacy / "embeddeddolt").mkdir(parents=True)
        (legacy / "config.yaml").write_text("issue-prefix: migrated\n", encoding="utf-8")

        plan = preview(workspace.id)
        migrate(workspace.id, plan["preview_sha256"], confirm=True)
        self.assertFalse(legacy.exists())

        bundle = self.create()
        self.calls.clear()
        self.restore_seen.clear()
        with (
            patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
            patch("mcp_lab.backup.run_bounded_process", side_effect=self.native()),
            patch(
                "mcp_lab.beads.ensure_workspace_store",
                side_effect=lambda root, workspace_id: workspace_store_path(workspace_id),
            ) as ensure,
        ):
            backup.restore_beads(bundle, project_root=self.project, workspace_id=workspace.id)

        ensure.assert_called_once_with(self.project, workspace.id)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["beads_dir"], str(self.state / "beads" / workspace.id))
        self.assertEqual(self.restore_seen[0]["payload"], f"snapshot of {workspace.id}\n")

    def test_restore_beads_requires_the_export_for_the_original_workspace(self) -> None:
        first, _ = self.workspace_with_store("alpha")
        bundle = self.create()
        late_root = self.root / "ws-late"
        late_root.mkdir()
        late = register_workspace("late", late_root)

        with patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")):
            with self.assertRaisesRegex(
                ValueError, "export captured for the original registered workspace",
            ):
                backup.restore_beads(bundle, project_root=self.project, workspace_id=late.id)


    def test_export_sync_runs_outside_the_maintenance_barrier(self) -> None:
        """A long native export must not leave the registry unreadable."""
        from mcp_lab.state import maintenance_lock

        self.workspace_with_store("alpha")
        original = backup._sync_beads_export
        observed: dict[str, bool] = {}

        def sync(project_root, export_root, temporary):
            # Shared readers (the Core worker and MCP tools) still get in, and
            # no exclusive holder is present while the native stores sync.
            with maintenance_lock(timeout=2.0):
                observed["shared"] = True
            with maintenance_lock(exclusive=True, timeout=2.0):
                observed["exclusive_free"] = True
            return original(project_root, export_root, temporary)

        with patch("mcp_lab.backup._sync_beads_export", sync):
            bundle = self.create()

        self.assertEqual(observed, {"shared": True, "exclusive_free": True})
        manifest = backup.verify_backup(bundle)
        self.assertEqual(len(manifest["beads_stores"]), 1)
        self.assertTrue(any(key.endswith("/tasks.dolt") for key in manifest["beads_files"]))

if __name__ == "__main__":
    unittest.main()
