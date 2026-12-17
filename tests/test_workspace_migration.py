"""Relocation of workspace-local Beads and OpenSpec data into private state.

The originals are renamed aside inside the workspace, never deleted, and rollback
only succeeds while both the private copy and the quarantine still match the
digests recorded at migration time.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from mcp_lab import backup, spec_storage
from mcp_lab.beads import _external_store_is_valid, ensure_workspace_store, workspace_store_path
from mcp_lab.cli import main
from mcp_lab.state import _database, private_state_dir, register_workspace
from mcp_lab.store_migration import (
    MigrationError, RECEIPT_DIRNAME, migrate, preview, receipt, rollback,
)


class WorkspaceMigrationTests(unittest.TestCase):
    """One owner-only temp root per test; legacy data lives in the workspace."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="mcp-lab-migration-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        os.chmod(self.root, 0o700)
        self.state = self.root / "state"
        self.source = self.root / "source"
        self.source.mkdir()
        self.enterContext(patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(self.state), "MCP_LAB_ROOT": str(self.root)},
            clear=False,
        ))
        self.workspace = register_workspace("legacy project", self.source)

        beads = self.source / ".beads"
        (beads / "embeddeddolt").mkdir(parents=True)
        (beads / "config.yaml").write_text("issue-prefix: legacy\n", encoding="utf-8")
        (beads / "embeddeddolt" / "tasks.dolt").write_text("legacy tasks\n", encoding="utf-8")

        specs = self.source / "openspec"
        (specs / "changes" / "feature").mkdir(parents=True)
        (specs / "specs" / "auth").mkdir(parents=True)
        (specs / "changes" / "feature" / "proposal.md").write_text("# before\n", encoding="utf-8")
        (specs / "specs" / "auth" / "spec.md").write_text("## Requirement\n\nThe store is keyed by UUID.\n",
                                                          encoding="utf-8")

    def private_beads(self) -> Path:
        return private_state_dir() / "beads" / self.workspace.id

    def private_specs(self) -> Path:
        return private_state_dir() / "specs" / self.workspace.id

    def apply(self) -> dict:
        plan = preview(self.workspace.id)
        return migrate(self.workspace.id, plan["preview_sha256"], confirm=True)

    def test_preview_lists_both_trees_without_touching_them(self) -> None:
        plan = preview(self.workspace.id)
        self.assertEqual({kind["kind"] for kind in plan["kinds"]}, {"beads", "specs"})
        self.assertEqual(plan["name"], "legacy project")
        self.assertEqual(plan["path"], str(self.source))
        self.assertTrue(all(kind["digest"] for kind in plan["kinds"]))
        self.assertTrue(all(kind["tracked"] for kind in plan["kinds"] if kind["kind"] == "specs"))
        self.assertFalse((self.state / "beads").exists())
        self.assertFalse((self.state / "specs").exists())
        self.assertFalse((self.state / RECEIPT_DIRNAME).exists())
        self.assertEqual(sorted(entry.name for entry in self.source.iterdir()), [".beads", "openspec"])

    def test_migrate_requires_explicit_confirmation(self) -> None:
        plan = preview(self.workspace.id)
        with self.assertRaisesRegex(MigrationError, "requires explicit confirmation"):
            migrate(self.workspace.id, plan["preview_sha256"])

    def test_migrate_requires_the_current_preview_digest(self) -> None:
        plan = preview(self.workspace.id)
        (self.source / "openspec" / "changes" / "feature" / "proposal.md").write_text(
            "# changed after preview\n", encoding="utf-8",
        )
        with self.assertRaisesRegex(MigrationError, "stale migration preview"):
            migrate(self.workspace.id, plan["preview_sha256"], confirm=True)
        self.assertTrue((self.source / "openspec").is_dir())
        self.assertIsNone(receipt(self.workspace.id))

    def test_migration_moves_both_trees_and_quarantines_the_originals(self) -> None:
        result = self.apply()

        self.assertEqual(result["status"], "migrated")
        self.assertTrue(_external_store_is_valid(self.private_beads()))
        self.assertEqual(
            (self.private_beads() / "embeddeddolt" / "tasks.dolt").read_text(), "legacy tasks\n",
        )
        self.assertEqual(workspace_store_path(self.workspace.id), self.private_beads())
        self.assertFalse((self.source / ".beads").exists())
        self.assertFalse((self.source / "openspec").exists())

        quarantined = sorted(entry.name for entry in self.source.iterdir())
        self.assertEqual(len(quarantined), 2)
        self.assertTrue(all(".migrated-" in name for name in quarantined))
        beads_quarantine = self._quarantine(".beads")
        self.assertEqual(beads_quarantine.name, ".beads.migrated-recovery")
        specs_quarantine = self._quarantine("openspec")
        self.assertEqual(
            (beads_quarantine / "embeddeddolt" / "tasks.dolt").read_text(), "legacy tasks\n",
        )
        self.assertEqual(
            (specs_quarantine / "changes" / "feature" / "proposal.md").read_text(), "# before\n",
        )

    def test_interrupted_beads_move_does_not_initialize_empty_store(self) -> None:
        # A terminated process cannot run ExitStack compensation. Interrupt
        # immediately after renaming this fixture's original Beads directory.
        interrupt = """
import os
import sys
from pathlib import Path
from unittest.mock import patch
from mcp_lab.store_migration import migrate, preview

workspace_id, source = sys.argv[1:]
old = Path(source) / ".beads"
rename = Path.rename
def move_then_stop(path, target):
    moved = rename(path, target)
    if path == old:
        os._exit(73)
    return moved

plan = preview(workspace_id)
with patch.object(Path, "rename", move_then_stop):
    migrate(workspace_id, plan["preview_sha256"], confirm=True)
"""
        child = subprocess.run(
            [sys.executable, "-c", interrupt, self.workspace.id, str(self.source)],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(child.returncode, 73, child.stderr)
        original = self._quarantine(".beads")
        self.assertEqual((original / "embeddeddolt" / "tasks.dolt").read_text(), "legacy tasks\n")
        self.assertFalse((self.source / ".beads").exists())
        self.assertIsNone(receipt(self.workspace.id))

        with patch("mcp_lab.artifacts.component_install_status", side_effect=AssertionError("would provision")):
            with self.assertRaisesRegex(ValueError, "quarantined Beads history"):
                ensure_workspace_store(self.root, self.workspace.id)
        self.assertFalse(self.private_beads().exists())

        # Restoring the original path in this isolated fixture brings the
        # original store back without provisioning another database.
        local = original.rename(self.source / ".beads")
        self.assertEqual(ensure_workspace_store(self.root, self.workspace.id), local)
        self.assertEqual((local / "embeddeddolt" / "tasks.dolt").read_text(), "legacy tasks\n")

    def test_rollback_accepts_legacy_timestamped_beads_quarantine(self) -> None:
        self.apply()
        recorded = receipt(self.workspace.id)
        assert recorded is not None
        entry = recorded["kinds"]["beads"]
        old_layout = self.source / ".beads.migrated-20261215T000000000000Z"
        Path(entry["quarantine"]).rename(old_layout)
        entry["quarantine"] = str(old_layout)
        (self.state / RECEIPT_DIRNAME / self.workspace.id / "receipt.json").write_text(json.dumps(recorded))

        rollback(self.workspace.id, confirm=True)
        self.assertEqual(workspace_store_path(self.workspace.id), self.source / ".beads")
        self.assertFalse(old_layout.exists())

    def test_migrated_specs_keep_the_private_layout_and_their_own_history(self) -> None:
        self.apply()
        published = self.private_specs()

        self.assertTrue((published / ".git").is_dir())
        self.assertTrue((published / "openspec" / "changes" / "feature" / "proposal.md").is_file())
        self.assertTrue((published / "openspec" / "specs" / "auth" / "spec.md").is_file())
        # The relocated tree must not gain a nested openspec/openspec directory.
        self.assertFalse((published / "openspec" / "openspec").exists())
        self.assertEqual(spec_storage.select(self.workspace.id, self.source), published)

        revision = spec_storage.verify_history(published, private_state_dir())
        self.assertEqual(
            subprocess.check_output(
                ["git", "show", f"{revision}:openspec/changes/feature/proposal.md"],
                cwd=published, text=True, timeout=10,
            ),
            "# before\n",
        )

    def test_receipt_records_the_migration(self) -> None:
        plan = preview(self.workspace.id)
        result = self.apply()
        recorded = receipt(self.workspace.id)

        self.assertIsNotNone(recorded)
        assert recorded is not None
        self.assertEqual(recorded["schema"], 1)
        self.assertEqual(recorded["workspace_id"], self.workspace.id)
        self.assertEqual(recorded["preview_sha256"], plan["preview_sha256"])
        self.assertEqual({kind for kind in recorded["kinds"]}, {"beads", "specs"})
        self.assertEqual(recorded["kinds"]["beads"]["target"], str(self.private_beads()))
        self.assertEqual(recorded["kinds"]["specs"]["target"], str(self.private_specs()))
        self.assertTrue(Path(recorded["kinds"]["beads"]["quarantine"]).is_dir())
        self.assertEqual(result["receipt"], str(self.state / RECEIPT_DIRNAME / self.workspace.id / "receipt.json"))
        self.assertEqual(
            stat.S_IMODE((self.state / RECEIPT_DIRNAME / self.workspace.id / "receipt.json").lstat().st_mode), 0o600,
        )
        self.assertEqual(recorded["binding"], {"exists": False, "private_specs": 0, "git_anchor": None})

    def test_a_second_migration_is_refused(self) -> None:
        self.apply()
        # The legacy trees are gone, so a fresh preview has nothing left to move.
        with self.assertRaisesRegex(MigrationError, "nothing to migrate"):
            preview(self.workspace.id)
        self.assertIsNotNone(receipt(self.workspace.id))

    def test_migrate_preview_rollback_migrate_rollback_repeats_cleanly(self) -> None:
        """A rollback must leave the workspace exactly as previewable as before.

        The live sequence was preview, migrate, status, rollback, preview, migrate:
        the receipt directory left behind by rollback used to make the second
        migration fail mid-publish, after the data had already moved.
        """
        first = self.apply()
        self.assertEqual(first["status"], "migrated")
        rollback(self.workspace.id, confirm=True)

        second = self.apply()
        self.assertEqual(second["status"], "migrated")
        recorded = receipt(self.workspace.id)
        self.assertIsNotNone(recorded)
        assert recorded is not None
        self.assertEqual(
            stat.S_IMODE((Path(recorded["kinds"]["specs"]["target"]) / "openspec" / "changes" / "feature" / "proposal.md").lstat().st_mode), 0o600,
        )
        self.assertEqual((self.private_specs() / "openspec" / "changes" / "feature" / "proposal.md").read_text(), "# before\n")
        self.assertEqual(spec_storage.select(self.workspace.id, self.source), self.private_specs())
        self.assertEqual(self._staged_leftovers(), [])

        rollback(self.workspace.id, confirm=True)
        self.assertIsNone(receipt(self.workspace.id))
        # A completed rollback leaves no receipt directory to collide with later work.
        self.assertFalse((self.state / RECEIPT_DIRNAME / self.workspace.id).exists())
        self.assertEqual(sorted(entry.name for entry in self.source.iterdir()), [".beads", "openspec"])
        self.assertEqual(spec_storage.select(self.workspace.id, self.source), self.source)
        self.assertEqual(workspace_store_path(self.workspace.id), self.source / ".beads")

    def test_migration_reuses_a_receipt_directory_left_by_a_crashed_run(self) -> None:
        (self.state / RECEIPT_DIRNAME).mkdir(mode=0o700)
        orphan = self.state / RECEIPT_DIRNAME / self.workspace.id
        orphan.mkdir(mode=0o700)

        result = self.apply()
        self.assertEqual(result["receipt"], str(orphan / "receipt.json"))
        self.assertTrue(receipt(self.workspace.id)["kinds"])

    def test_a_receipt_write_failure_leaves_nothing_relocated(self) -> None:
        plan = preview(self.workspace.id)
        with patch("mcp_lab.store_migration._write_receipt", side_effect=OSError("receipt write failed")):
            with self.assertRaisesRegex(MigrationError, "workspace migration failed: receipt write failed"):
                migrate(self.workspace.id, plan["preview_sha256"], confirm=True)

        # The renames are undone in the same barrier that records the receipt, so
        # the workspace cannot end up relocated without something to roll it back.
        self.assertEqual(sorted(entry.name for entry in self.source.iterdir()), [".beads", "openspec"])
        self.assertFalse(self.private_beads().exists())
        self.assertFalse(self.private_specs().exists())
        self.assertIsNone(receipt(self.workspace.id))
        self.assertEqual(spec_storage.select(self.workspace.id, self.source), self.source)
        self.assertEqual(workspace_store_path(self.workspace.id), self.source / ".beads")
        self.assertEqual(self._staged_leftovers(), [])

    def test_a_receipt_directory_shared_with_another_user_is_refused(self) -> None:
        (self.state / RECEIPT_DIRNAME).mkdir(mode=0o700)
        orphan = self.state / RECEIPT_DIRNAME / self.workspace.id
        orphan.mkdir(mode=0o755)
        orphan.chmod(0o755)

        with self.assertRaisesRegex(MigrationError, "workspace migration failed"):
            self.apply()
        self.assertTrue((self.source / "openspec").is_dir())
        self.assertFalse(self.private_specs().exists())
        self.assertIsNone(receipt(self.workspace.id))

    def test_rollback_restores_both_original_paths(self) -> None:
        self.apply()
        restored = rollback(self.workspace.id, confirm=True)

        self.assertEqual(restored["status"], "rolled back")
        self.assertEqual(sorted(entry.name for entry in self.source.iterdir()), [".beads", "openspec"])
        self.assertEqual(
            (self.source / ".beads" / "embeddeddolt" / "tasks.dolt").read_text(), "legacy tasks\n",
        )
        self.assertEqual(
            (self.source / "openspec" / "changes" / "feature" / "proposal.md").read_text(), "# before\n",
        )
        # Neither layout may compete afterwards: the private copies are gone.
        self.assertFalse(self.private_beads().exists())
        self.assertFalse(self.private_specs().exists())
        self.assertIsNone(receipt(self.workspace.id))
        self.assertEqual(spec_storage.select(self.workspace.id, self.source), self.source)
        self.assertEqual(workspace_store_path(self.workspace.id), self.source / ".beads")

    def test_registry_restore_keeps_the_live_migration_reversible(self) -> None:
        self.apply()
        original = receipt(self.workspace.id)
        bundle = backup.create_backup()
        self.assertFalse((bundle / "state" / RECEIPT_DIRNAME).exists())
        backup.restore_backup(bundle)
        self.assertEqual(receipt(self.workspace.id), original)
        self.assertEqual(rollback(self.workspace.id, confirm=True)["status"], "rolled back")
        self.assertEqual(workspace_store_path(self.workspace.id), self.source / ".beads")
        self.assertEqual(spec_storage.select(self.workspace.id, self.source), self.source)

    def test_pre_migration_registry_cannot_orphan_a_private_openspec_store(self) -> None:
        bundle = backup.create_backup()
        self.apply()
        with self.assertRaisesRegex(ValueError, "omits live OpenSpec"):
            backup.restore_backup(bundle)
        self.assertFalse(list(self.root.glob("pre-restore-*")))
        self.assertEqual(rollback(self.workspace.id, confirm=True)["status"], "rolled back")

    def test_registry_restore_cannot_unregister_a_beads_only_migration(self) -> None:
        bundle = backup.create_backup()
        later = self.root / "later"
        later.mkdir()
        (self.source / ".beads").rename(later / ".beads")
        workspace = register_workspace("later", later)
        plan = preview(workspace.id)
        migrate(workspace.id, plan["preview_sha256"], confirm=True)
        with self.assertRaisesRegex(ValueError, "migration receipt"):
            backup.restore_backup(bundle)
        self.assertFalse(list(self.root.glob("pre-restore-*")))
        self.assertEqual(rollback(workspace.id, confirm=True)["status"], "rolled back")

    def test_beads_only_rollback_preserves_a_later_openspec_binding(self) -> None:
        (self.source / "openspec").rename(self.root / "elsewhere")
        self.assertEqual(set(self.apply()["kinds"]), {"beads"})
        stage = self.state / "later-specs"
        stage.mkdir(mode=0o700)
        spec_storage.scaffold(stage)
        (stage / "openspec" / "changes" / "draft.md").write_text("new draft")
        spec_storage.snapshot(stage, initialize=True)
        target = spec_storage.publish(self.workspace.id, self.source, stage)
        rollback(self.workspace.id, confirm=True)
        self.assertEqual(workspace_store_path(self.workspace.id), self.source / ".beads")
        self.assertEqual(spec_storage.select(self.workspace.id, self.source), target)

    def test_rollback_cleanup_failure_leaves_the_originals_active(self) -> None:
        self.apply()
        with patch("mcp_lab.store_migration._remove", side_effect=OSError("cleanup refused")):
            result = rollback(self.workspace.id, confirm=True)
        self.assertEqual(result["status"], "rolled back")
        self.assertTrue(Path(result["cleanup_pending"]).is_dir())
        self.assertIsNone(receipt(self.workspace.id))
        self.assertEqual(workspace_store_path(self.workspace.id), self.source / ".beads")
        self.assertEqual(spec_storage.select(self.workspace.id, self.source), self.source)
        self.assertEqual(self.apply()["status"], "migrated")

    def test_rollback_failure_before_commit_can_be_retried(self) -> None:
        self.apply()
        original = receipt(self.workspace.id)
        marker = self.state / f"beads-{self.workspace.id}.ready"
        with patch("mcp_lab.store_migration._restore_binding", side_effect=sqlite3.OperationalError("busy")):
            with self.assertRaisesRegex(sqlite3.OperationalError, "busy"):
                rollback(self.workspace.id, confirm=True)
        self.assertTrue(marker.is_file())
        self.assertEqual(receipt(self.workspace.id), original)
        self.assertEqual(workspace_store_path(self.workspace.id), self.private_beads())
        self.assertEqual(spec_storage.select(self.workspace.id, self.source), self.private_specs())
        self.assertEqual(self._staged_leftovers(), [])
        self.assertEqual(rollback(self.workspace.id, confirm=True)["status"], "rolled back")

    def test_rollback_refuses_when_the_private_copy_changed(self) -> None:
        self.apply()
        (self.private_beads() / "config.yaml").write_text("issue-prefix: drifted\n", encoding="utf-8")

        with self.assertRaisesRegex(MigrationError, "changed after migration"):
            rollback(self.workspace.id, confirm=True)
        self.assertTrue(self.private_beads().is_dir())
        self.assertTrue(self._quarantine(".beads").is_dir())
        self.assertIsNotNone(receipt(self.workspace.id))

    def test_rollback_refuses_when_the_quarantine_changed(self) -> None:
        self.apply()
        quarantine = self._quarantine(".beads")
        (quarantine / "config.yaml").write_text("tampered\n", encoding="utf-8")

        with self.assertRaisesRegex(MigrationError, "quarantine changed"):
            rollback(self.workspace.id, confirm=True)
        self.assertTrue(self.private_beads().is_dir())
        self.assertTrue(quarantine.is_dir())

    def test_rollback_requires_explicit_confirmation(self) -> None:
        self.apply()
        with self.assertRaisesRegex(MigrationError, "rollback requires explicit confirmation"):
            rollback(self.workspace.id)

    def test_preview_refuses_a_workspace_with_both_beads_layouts(self) -> None:
        store_root = private_state_dir() / "beads"
        store_root.mkdir(mode=0o700, exist_ok=True)
        competing = store_root / self.workspace.id
        competing.mkdir(mode=0o700)
        (competing / "embeddeddolt").mkdir()
        (competing / "config.yaml").write_text("issue-prefix: external\n", encoding="utf-8")

        with self.assertRaisesRegex(MigrationError, "both workspace-local and external Beads stores exist"):
            preview(self.workspace.id)

    def test_preview_refuses_a_workspace_without_legacy_data(self) -> None:
        other = self.root / "other"
        other.mkdir()
        clean = register_workspace("clean", other)
        with self.assertRaisesRegex(MigrationError, "nothing to migrate"):
            preview(clean.id)

    def test_receipt_rejects_a_malformed_workspace_id(self) -> None:
        with self.assertRaisesRegex(MigrationError, "canonical registered workspace ID"):
            receipt("../../escape")

    def test_apply_failure_restores_the_quarantine_and_leaves_no_private_copy(self) -> None:
        plan = preview(self.workspace.id)
        with patch("mcp_lab.spec_storage.publish", side_effect=OSError("publish failed")):
            with self.assertRaisesRegex(MigrationError, "workspace migration failed: publish failed"):
                migrate(self.workspace.id, plan["preview_sha256"], confirm=True)

        # Beads moved first, so compensation must put it back and drop the private copy.
        self.assertEqual(sorted(entry.name for entry in self.source.iterdir()), [".beads", "openspec"])
        self.assertEqual(
            (self.source / ".beads" / "embeddeddolt" / "tasks.dolt").read_text(), "legacy tasks\n",
        )
        self.assertFalse(self.private_beads().exists())
        self.assertFalse(self.private_specs().exists())
        self.assertIsNone(receipt(self.workspace.id))
        self.assertEqual(workspace_store_path(self.workspace.id), self.source / ".beads")
        self.assertEqual(spec_storage.select(self.workspace.id, self.source), self.source)
        self.assertEqual(self._staged_leftovers(), [])

    def test_staging_failure_leaves_no_scratch_copy(self) -> None:
        plan = preview(self.workspace.id)
        with patch("mcp_lab.spec_storage.snapshot", side_effect=OSError("snapshot failed")):
            with self.assertRaisesRegex(MigrationError, "workspace migration failed: snapshot failed"):
                migrate(self.workspace.id, plan["preview_sha256"], confirm=True)

        self.assertEqual(sorted(entry.name for entry in self.source.iterdir()), [".beads", "openspec"])
        self.assertFalse(self.private_beads().exists())
        self.assertFalse(self.private_specs().exists())
        self.assertIsNone(receipt(self.workspace.id))
        self.assertEqual(self._staged_leftovers(), [])

    def test_busy_sqlite_commit_does_not_leave_competing_openspec_trees(self) -> None:
        @contextmanager
        def blocked_commit():
            # A separate reader allows BEGIN IMMEDIATE but blocks COMMIT.
            with _database() as db, closing(sqlite3.connect(self.state / "state.sqlite3")) as reader:
                reader.execute("BEGIN")
                reader.execute("SELECT id FROM workspaces").fetchone()
                db.execute("PRAGMA busy_timeout = 1")
                yield db

        with patch.object(spec_storage, "_database", blocked_commit):
            with self.assertRaisesRegex(MigrationError, "database is locked"):
                self.apply()
        self.assertFalse(self.private_specs().exists())
        self.assertFalse(self.private_beads().exists())
        self.assertIsNone(receipt(self.workspace.id))
        self.assertEqual(self._staged_leftovers(), [])
        self.assertEqual(self.apply()["status"], "migrated")

    def test_migration_and_rollback_keep_the_git_anchor(self) -> None:
        anchor = "a" * 40
        with _database() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO workspace_bindings (workspace_id, git_anchor) VALUES (?, ?) "
                "ON CONFLICT(workspace_id) DO UPDATE SET git_anchor=excluded.git_anchor",
                (self.workspace.id, anchor),
            )
            db.commit()

        self.apply()
        recorded = receipt(self.workspace.id)
        assert recorded is not None
        # The receipt stores the binding as it was before migration; publish() sets
        # private_specs afterwards, and rollback must put the anchor back untouched.
        self.assertEqual(recorded["binding"], {"exists": True, "private_specs": 0, "git_anchor": anchor})
        self.assertEqual(recorded["marker_added"], True)

        rollback(self.workspace.id, confirm=True)
        with _database() as db:
            row = db.execute(
                "SELECT private_specs, git_anchor FROM workspace_bindings WHERE workspace_id=?",
                (self.workspace.id,),
            ).fetchone()
        assert row is not None
        self.assertEqual(int(row["private_specs"]), 0)
        self.assertEqual(row["git_anchor"], anchor)
        self.assertEqual(sorted(entry.name for entry in self.source.iterdir()), [".beads", "openspec"])

    def _staged_leftovers(self) -> list[str]:
        parent = self.state / RECEIPT_DIRNAME
        if not parent.is_dir():
            return []
        return [entry.name for entry in parent.iterdir() if entry.name != self.workspace.id]

    def _quarantine(self, prefix: str) -> Path:
        return next(self.source.glob(f"{prefix}.migrated-*"))

    def run_cli(self, arguments: list[str]) -> tuple[int, dict]:
        output = StringIO()
        with redirect_stdout(output):
            code = main(arguments)
        payload = json.loads(output.getvalue() or "{}")
        return code, payload

    def test_cli_previews_then_applies_then_reports_and_rolls_back(self) -> None:
        plan = self.run_cli(["workspace", "store-migrate", self.workspace.id])[1]
        self.assertEqual(plan["status"], "previewed")

        applied = self.run_cli(
            ["workspace", "store-migrate", self.workspace.id, "--confirm-preview", plan["preview_sha256"]],
        )[1]
        self.assertEqual(applied["status"], "migrated")

        status = self.run_cli(["workspace", "store-status", self.workspace.id])[1]
        self.assertEqual(status["workspace_id"], self.workspace.id)
        self.assertIn("kinds", status)

        rolled_back = self.run_cli(["workspace", "store-rollback", self.workspace.id, "--confirm"])[1]
        self.assertEqual(rolled_back["status"], "rolled back")
        final = self.run_cli(["workspace", "store-status", self.workspace.id])[1]
        self.assertEqual(final["status"], "not migrated")


class CliInventoryTests(unittest.TestCase):
    def parser(self) -> object:
        from mcp_lab.cli import _parser

        return _parser()

    def test_migration_parser_accepts_the_documented_flags(self) -> None:
        parser = self.parser()
        args = parser.parse_args(["workspace", "store-migrate", "abc", "--confirm-preview", "0" * 64])
        self.assertEqual(args.handler, "workspace_store_migrate")
        self.assertEqual(args.confirm_preview, "0" * 64)

        rollback_args = parser.parse_args(["workspace", "store-rollback", "abc", "--confirm"])
        self.assertEqual(rollback_args.handler, "workspace_store_rollback")
        self.assertTrue(rollback_args.confirm)

        status_args = parser.parse_args(["workspace", "store-status", "abc"])
        self.assertEqual(status_args.handler, "workspace_store_status")

        backup_args = parser.parse_args(["backup", "create", "--beads-all", "/tmp/export", "--beads-quiesced"])
        self.assertEqual(backup_args.beads_all, Path("/tmp/export"))

    def test_backup_rejects_two_beads_sources_in_one_command(self) -> None:
        parser = self.parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["backup", "create", "--beads-all", "/tmp/export", "--sync-beads", "id", "/tmp/one"])


class WorkerStagingIgnoresQuarantineTests(unittest.TestCase):
    """A migration quarantine must never be copied into a bounded worker tmpfs."""

    def skip(self) -> object:
        import ast

        from mcp_lab import docker_worker

        tree = ast.parse(docker_worker._BOOT)
        function = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "skip_source_objects"
        )
        namespace: dict[str, object] = {}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<worker-bootstrap>", "exec"), namespace)
        return namespace["skip_source_objects"]

    def test_quarantine_prefixes_are_skipped_and_sources_are_kept(self) -> None:
        skip = self.skip()
        names = [
            ".beads", ".venv", "src", "tests",
            ".beads.migrated-20261215T000000Z", "openspec.migrated-20261215T000000Z",
        ]
        self.assertEqual(
            skip("/source", names),
            {".beads", ".venv", ".beads.migrated-20261215T000000Z", "openspec.migrated-20261215T000000Z"},
        )
        self.assertEqual(skip("/source/.git", ["objects", "refs"]), {"objects"})


if __name__ == "__main__":
    unittest.main()
