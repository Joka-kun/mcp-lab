"""Exercise identity repair with real repositories and a disposable registry."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from mcp_lab import project_git, projects, state


class RepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.catalog = self.root / "catalog"
        self.catalog.mkdir()
        env = patch.dict(os.environ, {"MCP_LAB_PROJECTS_ROOT": str(self.catalog),
                                      "MCP_LAB_STATE_DIR": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.old = self.catalog / "old"
        self.new = self.catalog / "new"
        self.repo(self.old, "original")
        self.project = projects.attach_project("Example", path=self.old, repository=None, remote=None)
        self.wid = self.project.workspace_id

    def git(self, path, *args):
        return subprocess.check_output(["git", "-c", "user.name=Tester", "-c",
            "user.email=t@example.org", *args], cwd=path, text=True, timeout=10).strip()

    def repo(self, path, data):
        path.mkdir()
        self.git(path, "init", "-q")
        (path / "file").write_text(data)
        self.git(path, "add", "file")
        self.git(path, "commit", "-qm", "base")

    def preview(self):
        return project_git.repair_preview(self.wid, str(self.new))

    def apply(self, plan, **kwargs):
        return project_git.repair_workspace(self.wid, str(self.new), plan["preview_sha256"],
                                            confirm=True, **kwargs)

    def test_move_attached_preserves_both_ids(self):
        result = project_git.move_project(self.wid, str(self.new), confirm=True)
        self.assertEqual(result["workspace_id"], self.wid)
        self.assertEqual(projects.get_project(self.project.id).path, str(self.new))
        self.assertEqual(state.get_workspace(self.wid).name, "Example")

    def test_restore_checks_the_current_workspace_path_after_a_move(self):
        from mcp_lab import backup, store_migration

        (self.old / ".beads" / "embeddeddolt").mkdir(parents=True)
        (self.old / ".beads" / "config.yaml").write_text("issue-prefix: demo\n")
        plan = store_migration.preview(self.wid)
        store_migration.migrate(self.wid, plan["preview_sha256"], confirm=True)
        before = backup.create_backup()
        project_git.move_project(self.wid, str(self.new), confirm=True)
        after = backup.create_backup()
        with self.assertRaisesRegex(ValueError, "migration receipt"):
            backup.restore_backup(before)
        backup.restore_backup(after)
        self.assertEqual(state.resolve_workspace(self.wid)[1], self.new)
        self.assertIsNotNone(store_migration.receipt(self.wid))

    def test_cli_preview_then_confirm(self):
        from contextlib import redirect_stdout
        from io import StringIO
        import json
        from mcp_lab.cli import main
        self.old.rename(self.new)
        args = ["workspace", "repair", self.wid, str(self.new)]
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main(args), 0)
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["project_id"], self.project.id)
        with redirect_stdout(StringIO()):
            self.assertEqual(main(args + ["--confirm-preview", plan["preview_sha256"]]), 0)
        self.assertEqual(state.get_workspace(self.wid).path, str(self.new))

    def test_repair_keeps_history_and_leaves_files_untouched(self):
        self.old.rename(self.new)
        (self.new / "dirty").write_text("private")
        before = self.git(self.new, "status", "--porcelain")
        plan = self.preview()
        self.assertEqual(plan["evidence"], "commit")
        self.assertEqual(state.get_workspace(self.wid).path, str(self.old))
        with self.assertRaisesRegex(ValueError, "confirmation"):
            project_git.repair_workspace(self.wid, str(self.new), plan["preview_sha256"])
        self.apply(plan)
        self.assertEqual(projects.get_project(self.project.id).path, str(self.new))
        self.assertEqual(state.resolve_workspace(self.wid)[1], self.new)
        self.assertEqual(self.git(self.new, "status", "--porcelain"), before)

    def test_unrelated_or_registered_target_denied(self):
        self.old.rename(self.root / "lost")
        self.repo(self.new, "unrelated")
        with self.assertRaisesRegex(ValueError, "history"):
            self.preview()
        state.register_workspace("other", self.new)
        with self.assertRaisesRegex(ValueError, "registered"):
            self.preview()

    def test_refuse_when_old_exists_or_preview_is_stale(self):
        self.git(self.catalog, "clone", "-q", str(self.old), str(self.new))
        with self.assertRaisesRegex(ValueError, "still exists"):
            self.preview()
        self.old.rename(self.root / "lost")
        plan = self.preview()
        self.git(self.new, "commit", "--allow-empty", "-qm", "changed")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.apply(plan)
        self.assertEqual(state.get_workspace(self.wid).path, str(self.old))

    def test_unverified_legacy_binding_requires_separate_consent(self):
        self.repo(self.new, "new")
        # A legacy registration has no Git anchor or previous execution.
        missing = self.root / "missing"
        missing.mkdir()
        self.wid = state.register_workspace("prior", missing).id
        missing.rmdir()
        plan = self.preview()
        self.assertEqual(plan["evidence"], "unverified")
        with self.assertRaisesRegex(ValueError, "unverified"):
            self.apply(plan)
        self.apply(plan, allow_unverified=True)
        self.assertEqual(state.get_workspace(self.wid).path, str(self.new))

    def test_repair_rejects_symlink_and_outside(self):
        outside = self.root / "outside"
        self.old.rename(outside)
        self.new.symlink_to(outside, target_is_directory=True)
        for path in (self.new, outside, self.catalog / ".." / "outside"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                project_git.repair_preview(self.wid, str(path))

    def test_active_work_blocks_move_and_repair(self):
        import json
        with state._database() as db:
            db.execute("INSERT INTO workflow_runs VALUES ('run', 'queued', NULL, ?)",
                       (json.dumps({"workspace_id": self.wid}),))
        with self.assertRaisesRegex((ValueError, project_git.ProjectGitError), "active"):
            project_git.move_project(self.wid, str(self.new), confirm=True)
        self.assertTrue(self.old.is_dir())
        self.old.rename(self.new)
        with self.assertRaisesRegex(ValueError, "active"):
            self.preview()

    def test_move_refuses_linked_destination_parent(self):
        (self.catalog / "link").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(project_git.ProjectGitError):
            project_git.move_project(self.wid, "link/escape", confirm=True)
        self.assertTrue(self.old.is_dir())
        self.assertFalse((self.root / "escape").exists())

    def test_move_refuses_linked_worktrees_in_both_directions(self):
        extra = self.catalog / "linked"
        self.git(self.old, "worktree", "add", "-qb", "linked", str(extra))
        linked_id = state.register_workspace("linked", extra).id
        for wid in (self.wid, linked_id):
            with self.subTest(wid=wid), self.assertRaisesRegex(project_git.ProjectGitError, "worktree"):
                project_git.move_project(wid, str(self.new), confirm=True)
            self.assertFalse(self.new.exists())
            self.assertTrue(extra.exists())

    def test_registered_child_prevents_move(self):
        child = self.old / "child"
        child.mkdir()
        state.register_workspace("child", child)
        with self.assertRaisesRegex(project_git.ProjectGitError, "nested"):
            project_git.move_project(self.wid, str(self.new), confirm=True)
        self.assertTrue(child.is_dir())

    def test_repair_rejects_lost_private_specs(self):
        self.old.rename(self.new)
        with state._database() as db:
            db.execute("UPDATE workspace_bindings SET private_specs=1 WHERE workspace_id=?", (self.wid,))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.preview()
        self.assertEqual(state.get_workspace(self.wid).path, str(self.old))

    def test_move_refuses_unrelated_repository_at_same_path(self):
        self.old.rename(self.root / "lost")
        self.repo(self.old, "replacement")
        with self.assertRaisesRegex(project_git.ProjectGitError, "history"):
            project_git.move_project(self.wid, str(self.new), confirm=True)
        self.assertTrue(self.old.is_dir())

    def test_repair_checks_private_spec_history_and_revision(self):
        from mcp_lab import spec_storage
        store = self.root / "state" / "specs" / self.wid
        store.parent.mkdir(mode=0o700)
        store.mkdir(mode=0o700)
        spec_storage.scaffold(store)
        doc = store / "openspec/specs/fixture.md"
        doc.write_text("before")
        spec_storage.snapshot(store, initialize=True)
        with state._database() as db:
            db.execute("UPDATE workspace_bindings SET private_specs=1 WHERE workspace_id=?", (self.wid,))
        self.old.rename(self.new)
        plan = self.preview()
        doc.write_text("after")
        spec_storage.snapshot(store)
        with self.assertRaisesRegex(ValueError, "stale"):
            self.apply(plan)
        (store / ".git/refs/heads/main").unlink()
        with self.assertRaisesRegex(ValueError, "history"):
            self.preview()
        self.assertEqual(state.get_workspace(self.wid).path, str(self.old))

    def test_failed_registration_rolls_back_physical_move(self):
        import sqlite3
        with patch.object(project_git, "_update_binding", side_effect=sqlite3.OperationalError("busy")):
            with self.assertRaisesRegex(project_git.ProjectGitError, "busy"):
                project_git.move_project(self.wid, str(self.new), confirm=True)
        self.assertFalse(self.new.exists())
        self.assertTrue((self.old / ".git").is_dir())
        self.assertEqual(projects.get_project(self.project.id).path, str(self.old))
