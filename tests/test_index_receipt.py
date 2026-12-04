from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from mcp_lab.index_receipt import (
    IndexReceiptError,
    capture_checkout,
    check_index_freshness,
    read_index_receipt,
    record_successful_index,
)


class IndexReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "workspace"
        self.repo.mkdir()
        self.state_dir = self.root / "state"
        self.workspace_id = str(uuid.uuid4())
        self.project_id = "workspace-" + self.workspace_id
        self.version = "0.12.1"
        self._git("init")
        self._git("config", "user.email", "mcp-lab-test@example.invalid")
        self._git("config", "user.name", "MCP Lab Test")
        (self.repo / "source.py").write_text("value = 1\n", encoding="utf-8")
        self._git("add", "source.py")
        self._git("commit", "-m", "initial")

    def _git(self, *arguments: str) -> str:
        result = subprocess.run(
            ["git", *arguments],
            cwd=self.repo,
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        return result.stdout.strip()

    def _record(self):
        before = capture_checkout(self.repo)
        return record_successful_index(
            self.workspace_id,
            self.project_id,
            self.repo,
            codebase_memory_version=self.version,
            index_mode="fast",
            before=before,
            state_dir=self.state_dir,
        )

    def _check(self, **overrides):
        values = {
            "workspace_id": self.workspace_id,
            "project_id": self.project_id,
            "workspace_root": self.repo,
            "codebase_memory_version": self.version,
            "state_dir": self.state_dir,
        }
        values.update(overrides)
        return check_index_freshness(**values)

    def test_successful_index_writes_private_atomic_receipt_and_is_fresh(self):
        receipt = self._record()
        freshness = self._check()
        self.assertTrue(freshness.is_fresh)
        self.assertEqual(freshness.status, "fresh")
        self.assertEqual(freshness.receipt, receipt)
        self.assertEqual(receipt.git_head_sha, self._git("rev-parse", "HEAD"))
        self.assertTrue(receipt.clean_tree)

        receipt_path = (
            self.state_dir / "codebase-memory" / "receipts" / f"{self.workspace_id}.json"
        )
        self.assertEqual(receipt_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(receipt_path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(receipt_path.parent.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.state_dir.stat().st_mode & 0o777, 0o700)
        raw = receipt_path.read_text(encoding="utf-8")
        self.assertNotIn("value = 1", raw)
        self.assertNotIn("source.py", raw)

    def test_git_environment_overrides_cannot_redirect_checkout_verification(self):
        with patch.dict(
            os.environ,
            {"GIT_DIR": str(self.root / "not-a-repository"), "GIT_WORK_TREE": str(self.root)},
            clear=False,
        ):
            snapshot = capture_checkout(self.repo)
        self.assertEqual(snapshot.workspace_root, str(self.repo.resolve()))
        self.assertTrue(snapshot.clean_tree)

    def test_missing_receipt_fails_closed(self):
        result = self._check()
        self.assertEqual(result.status, "missing")
        self.assertFalse(result.is_fresh)

    def test_dirty_checkout_cannot_be_recorded(self):
        before = capture_checkout(self.repo)
        (self.repo / "source.py").write_text("value = 2\n", encoding="utf-8")
        with self.assertRaisesRegex(IndexReceiptError, "changed during indexing"):
            record_successful_index(
                self.workspace_id,
                self.project_id,
                self.repo,
                codebase_memory_version=self.version,
                index_mode="fast",
                before=before,
                state_dir=self.state_dir,
            )
        self.assertEqual(self._check().status, "missing")

    def test_untracked_files_make_existing_receipt_stale(self):
        self._record()
        (self.repo / "new.py").write_text("new_value = True\n", encoding="utf-8")
        result = self._check()
        self.assertEqual(result.status, "stale")
        self.assertIn("uncommitted or untracked", result.reason)

    def test_committed_source_change_makes_receipt_stale(self):
        self._record()
        (self.repo / "source.py").write_text("value = 2\n", encoding="utf-8")
        self._git("add", "source.py")
        self._git("commit", "-m", "source update")
        result = self._check()
        self.assertEqual(result.status, "stale")
        self.assertIn("HEAD differs", result.reason)

    def test_index_starting_from_dirty_checkout_is_rejected(self):
        (self.repo / "local.py").write_text("dirty = True\n", encoding="utf-8")
        before = capture_checkout(self.repo)
        self.assertFalse(before.clean_tree)
        with self.assertRaisesRegex(IndexReceiptError, "clean Git checkout"):
            record_successful_index(
                self.workspace_id,
                self.project_id,
                self.repo,
                codebase_memory_version=self.version,
                index_mode="fast",
                before=before,
                state_dir=self.state_dir,
            )

    def test_codebase_memory_version_and_project_identity_are_bound(self):
        self._record()
        self.assertEqual(
            self._check(codebase_memory_version="0.12.2").status,
            "stale",
        )
        self.assertEqual(self._check(project_id="other-project").status, "stale")

    def test_workspace_identity_and_root_are_bound(self):
        self._record()
        self.assertEqual(self._check(workspace_id=str(uuid.uuid4())).status, "missing")
        other = self.root / "other"
        other.mkdir()
        subprocess.run(["git", "init"], cwd=other, check=True, capture_output=True)
        self.assertEqual(self._check(workspace_root=other).status, "stale")

    def test_invalid_schema_fails_closed(self):
        self._record()
        path = self.state_dir / "codebase-memory" / "receipts" / f"{self.workspace_id}.json"
        path.write_text('{"schema_version":99}\n', encoding="utf-8")
        result = self._check()
        self.assertEqual(result.status, "invalid")

    def test_receipt_symlink_is_rejected(self):
        self._record()
        receipt_dir = self.state_dir / "codebase-memory" / "receipts"
        outside = self.root / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        receipt_path = receipt_dir / f"{self.workspace_id}.json"
        receipt_path.unlink()
        receipt_path.symlink_to(outside)
        result = self._check()
        self.assertEqual(result.status, "invalid")
        self.assertIn("symlink", result.reason)

    def test_receipt_with_broad_permissions_is_rejected(self):
        self._record()
        path = self.state_dir / "codebase-memory" / "receipts" / f"{self.workspace_id}.json"
        path.chmod(0o644)
        result = self._check()
        self.assertEqual(result.status, "invalid")
        self.assertIn("0600", result.reason)

    def test_read_receipt_rejects_noncanonical_workspace_id(self):
        with self.assertRaisesRegex(IndexReceiptError, "canonical lowercase UUID"):
            read_index_receipt(self.workspace_id.replace("-", ""), state_dir=self.state_dir)

    def test_receipt_is_not_written_when_git_head_changes_during_index(self):
        before = capture_checkout(self.repo)
        (self.repo / "source.py").write_text("value = 3\n", encoding="utf-8")
        self._git("add", "source.py")
        self._git("commit", "-m", "concurrent source update")
        with self.assertRaisesRegex(IndexReceiptError, "changed during indexing"):
            record_successful_index(
                self.workspace_id,
                self.project_id,
                self.repo,
                codebase_memory_version=self.version,
                index_mode="fast",
                before=before,
                state_dir=self.state_dir,
            )
        self.assertEqual(self._check().status, "missing")


if __name__ == "__main__":
    unittest.main()
