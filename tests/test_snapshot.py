from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from mcp_lab import snapshot
from mcp_lab.snapshot import SnapshotError


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        (self.project / "src").mkdir(parents=True)
        (self.project / "__pycache__").mkdir()
        (self.project / "node_modules").mkdir()
        (self.project / "src" / "app.py").write_text("def f():\n    return 1\n")
        (self.project / "README.md").write_text("# proj\n")
        (self.project / "__pycache__" / "x.pyc").write_text("cache")
        (self.project / "node_modules" / "dep.js").write_text("dep")

    def files_under(self, directory: Path) -> list[str]:
        return sorted(str(p.relative_to(directory)) for p in directory.rglob("*") if p.is_file())

    def test_snapshot_copies_sources_and_skips_caches_build_and_dependencies(self):
        info = snapshot.create_snapshot(self.project, self.root / "snap")
        self.assertEqual(info.files, 2)
        self.assertEqual(info.method, "copy")
        self.assertEqual(self.files_under(self.root / "snap"), ["README.md", os.path.join("src", "app.py")])

    def test_snapshot_does_not_require_git(self):
        # A plain directory with no .git anywhere is a valid snapshot source.
        self.assertFalse((self.project / ".git").exists())
        info = snapshot.create_snapshot(self.project, self.root / "snap")
        self.assertEqual(info.files, 2)

    def test_snapshot_refuses_an_existing_destination(self):
        destination = self.root / "snap"
        destination.mkdir()
        with self.assertRaisesRegex(SnapshotError, "already exists"):
            snapshot.create_snapshot(self.project, destination)

    def test_snapshot_enforces_the_byte_bound_and_leaves_no_partial_copy(self):
        with self.assertRaisesRegex(SnapshotError, "byte bound"):
            snapshot.create_snapshot(self.project, self.root / "snap", max_bytes=10)
        self.assertFalse((self.root / "snap").exists())

    def test_snapshot_enforces_the_file_bound(self):
        with self.assertRaisesRegex(SnapshotError, "file bound"):
            snapshot.create_snapshot(self.project, self.root / "snap", max_files=1)
        self.assertFalse((self.root / "snap").exists())

    def test_diff_reports_added_removed_modified_and_text_content(self):
        before = self.root / "snap"
        snapshot.create_snapshot(self.project, before)
        (self.project / "src" / "app.py").write_text("def f():\n    return 2\n")
        (self.project / "src" / "new.py").write_text("new\n")
        os.remove(self.project / "README.md")
        diff = snapshot.diff_trees(before, self.project)
        self.assertEqual(diff.added, [os.path.join("src", "new.py")])
        self.assertEqual(diff.removed, ["README.md"])
        self.assertEqual(diff.modified, [os.path.join("src", "app.py")])
        self.assertTrue(diff.changed)
        self.assertIn("return 2", diff.contents[os.path.join("src", "app.py")])

    def test_diff_ignores_excluded_paths(self):
        before = self.root / "snap"
        snapshot.create_snapshot(self.project, before)
        (self.project / "__pycache__" / "x.pyc").write_text("changed cache")
        (self.project / "node_modules" / "dep.js").write_text("changed dep")
        diff = snapshot.diff_trees(before, self.project)
        self.assertFalse(diff.changed)

    def test_diff_reports_binary_changes_without_inline_content(self):
        before = self.root / "snap"
        snapshot.create_snapshot(self.project, before)
        binary = self.project / "data.bin"
        binary.write_bytes(b"\x00\x01\x02original")
        snapshot.create_snapshot(self.project, self.root / "snap2")
        binary.write_bytes(b"\x00\x01\x02modified")
        diff = snapshot.diff_trees(self.root / "snap2", self.project)
        self.assertEqual(diff.modified, ["data.bin"])
        self.assertNotIn("data.bin", diff.contents)

    def test_mirror_applies_a_work_area_to_the_project(self):
        work = self.root / "work"
        snapshot.create_snapshot(self.project, work)
        (work / "src" / "app.py").write_text("def f():\n    return 42\n")
        (work / "src" / "added.py").write_text("added\n")
        os.remove(work / "README.md")
        applied = snapshot.mirror(work, self.project)
        self.assertEqual(applied.modified, [os.path.join("src", "app.py")])
        self.assertEqual(applied.added, [os.path.join("src", "added.py")])
        self.assertEqual(applied.removed, ["README.md"])
        self.assertEqual((self.project / "src" / "app.py").read_text(), "def f():\n    return 42\n")
        self.assertFalse((self.project / "README.md").exists())

    def test_mirror_rolls_back_and_preserves_excluded_project_paths(self):
        backup = self.root / "backup"
        snapshot.create_snapshot(self.project, backup)
        (self.project / "src" / "app.py").write_text("def f():\n    return 999\n")
        (self.project / "src" / "extra.py").write_text("extra\n")
        os.remove(self.project / "README.md")
        # A cache appears in the project after the snapshot; rollback must not
        # delete it (the snapshot never carries excluded paths).
        (self.project / "__pycache__" / "new.pyc").write_text("new cache")
        snapshot.mirror(backup, self.project)
        self.assertEqual((self.project / "src" / "app.py").read_text(), "def f():\n    return 1\n")
        self.assertEqual((self.project / "README.md").read_text(), "# proj\n")
        self.assertFalse((self.project / "src" / "extra.py").exists())
        self.assertTrue((self.project / "__pycache__" / "new.pyc").exists())
        self.assertTrue((self.project / "node_modules" / "dep.js").exists())

    def test_mirror_creates_a_missing_target(self):
        target = self.root / "fresh"
        snapshot.mirror(self.project, target)
        self.assertEqual((target / "src" / "app.py").read_text(), "def f():\n    return 1\n")

    def test_mirror_refuses_a_non_directory_source(self):
        with self.assertRaisesRegex(SnapshotError, "source must be an existing directory"):
            snapshot.mirror(self.root / "missing", self.root / "target")

    def test_snapshot_refuses_nested_destination_before_creation(self):
        target = self.project / "nested" / "snapshot"
        with self.assertRaisesRegex(SnapshotError, "disjoint"):
            snapshot.create_snapshot(self.project, target)
        self.assertFalse(target.parent.exists())

    def test_mirror_refuses_overlapping_trees(self):
        with self.assertRaisesRegex(SnapshotError, "disjoint"):
            snapshot.mirror(self.project, self.project)
        with self.assertRaisesRegex(SnapshotError, "disjoint"):
            snapshot.mirror(self.project, self.project / "copy")

    def test_snapshot_refuses_managed_symlink_without_partial_copy(self):
        outside = self.root / "outside"
        outside.write_text("outside")
        (self.project / "link").symlink_to(outside)
        target = self.root / "snapshot"
        with self.assertRaisesRegex(SnapshotError, "unsupported file entry"):
            snapshot.create_snapshot(self.project, target)
        self.assertFalse(target.exists())

    def test_mirror_refuses_target_directory_symlink_before_mutation(self):
        work = self.root / "work"
        snapshot.create_snapshot(self.project, work)
        (work / "README.md").unlink()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "app.py").write_text("outside")
        (self.project / "src" / "app.py").unlink()
        (self.project / "src").rmdir()
        (self.project / "src").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(SnapshotError, "unsupported directory entry"):
            snapshot.mirror(work, self.project)
        self.assertEqual((outside / "app.py").read_text(), "outside")
        self.assertTrue((self.project / "README.md").is_file())

    def test_mirror_refuses_target_file_symlink(self):
        work = self.root / "work"
        snapshot.create_snapshot(self.project, work)
        outside = self.root / "outside"
        outside.write_text("outside")
        target = self.project / "README.md"
        target.unlink()
        target.symlink_to(outside)
        with self.assertRaisesRegex(SnapshotError, "unsupported file entry"):
            snapshot.mirror(work, self.project)
        self.assertEqual(outside.read_text(), "outside")

    def test_mirror_replaces_hardlinked_file_without_changing_external_inode(self):
        work = self.root / "work"
        snapshot.create_snapshot(self.project, work)
        outside = self.root / "outside"
        outside.write_text("old")
        target = self.project / "README.md"
        target.unlink()
        os.link(outside, target)
        (work / "README.md").write_text("new")
        snapshot.mirror(work, self.project)
        self.assertEqual(outside.read_text(), "old")
        self.assertEqual(target.read_text(), "new")

    def test_mirror_does_not_report_failed_removal_as_success(self):
        work = self.root / "work"
        snapshot.create_snapshot(self.project, work)
        (work / "README.md").unlink()
        with patch.object(Path, "unlink", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                snapshot.mirror(work, self.project)
        self.assertTrue((self.project / "README.md").exists())

    def test_mirror_preflights_file_directory_conflict(self):
        work = self.root / "work"
        snapshot.create_snapshot(self.project, work)
        (work / "README.md").unlink()
        (work / "README.md").mkdir()
        (work / "README.md" / "nested").write_text("new")
        with self.assertRaisesRegex(SnapshotError, "file/directory conflict"):
            snapshot.mirror(work, self.project)
        self.assertTrue((self.project / "README.md").is_file())

    def test_diff_refuses_missing_tree(self):
        with self.assertRaisesRegex(SnapshotError, "existing directory"):
            snapshot.diff_trees(self.root / "missing", self.project)

    def test_diff_omits_oversized_text_content(self):
        before = self.root / "before"
        (self.project / "large.txt").write_text("a" * 65537)
        snapshot.create_snapshot(self.project, before)
        (self.project / "large.txt").write_text("b" * 65537)
        diff = snapshot.diff_trees(before, self.project)
        self.assertIn("large.txt", diff.modified)
        self.assertNotIn("large.txt", diff.contents)

    def test_mode_only_change_is_detected_and_applied(self):
        work = self.root / "work"
        snapshot.create_snapshot(self.project, work)
        target = self.project / "src" / "app.py"
        target.chmod(0o644)
        (work / "src" / "app.py").chmod(0o755)
        self.assertIn(os.path.join("src", "app.py"), snapshot.diff_trees(self.project, work).modified)
        snapshot.mirror(work, self.project)
        self.assertEqual(target.stat().st_mode & 0o777, 0o755)


if __name__ == "__main__":
    unittest.main()