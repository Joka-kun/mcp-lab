"""Private OpenSpec lifecycle. The native CLI is stubbed only at the process boundary."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from mcp_lab import backup, openspec, state, workspace_metadata
from mcp_lab._process import ProcessResult


class PrivateSpecTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.source = self.root / "source"
        self.source.mkdir()
        self.enterContext(patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)}))
        self.wid = state.register_workspace("project", self.source).id
        self.external = self.state / "specs" / self.wid
        self.enterContext(patch.object(openspec, "component_install_status", return_value=Path("/fixture")))
        self.native = self.enterContext(patch.object(openspec, "_run_native", side_effect=self.cli))

    def cli(self, executable, args, *, cwd, **kwargs):
        self.assertNotEqual(cwd, self.source)
        if args[:2] == ["new", "change"]:
            change = cwd / "openspec" / "changes" / args[2]
            change.mkdir()
            (change / ".openspec.yaml").write_text("schema: spec-driven\n")
        return ProcessResult(0, "{}", "")

    def create(self):
        return openspec.create_change(self.root, self.wid, "feature", "test")

    def test_empty_reads_do_not_initialize(self):
        self.assertEqual(json.loads(openspec.list_items(self.root, self.wid).stdout)["changes"], [])
        self.assertEqual(json.loads(openspec.list_items(self.root, self.wid, specs=True).stdout)["specs"], [])
        openspec.instructions(self.root, self.wid, "create")
        self.assertFalse((self.state / "specs").exists())
        self.assertFalse(list(self.source.iterdir()))

    def test_concurrent_first_create_is_idempotent(self):
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(lambda _: self.create()["created"], range(2)))
        self.assertCountEqual(outcomes, [True, False])
        self.assertEqual(self.native.call_count, 1)
        self.assertTrue((self.external / ".git").is_dir())
        self.assertFalse(list(self.source.iterdir()))

    def test_private_artifact_history_and_restore(self):
        self.create()
        status = workspace_metadata.status(self.wid)["openspec"]
        self.assertEqual((status["location"], status["status"]), ("external", "ready"))
        artifact = (self.wid, "feature", "proposal")
        first = openspec.write_artifact(*artifact, "before")
        bundle = backup.create_backup()
        openspec.write_artifact(*artifact, "after", expected_sha256=first["sha256"])
        state.rename_workspace(self.wid, "Renamed", "project")
        self.assertEqual(openspec.read_artifact(*artifact)["content"], "after")
        backup.restore_backup(bundle)
        self.assertEqual(openspec.read_artifact(*artifact)["content"], "before")
        self.assertEqual(subprocess.check_output(
            ["git", "show", "HEAD:openspec/changes/feature/proposal.md"],
            cwd=self.external, text=True, timeout=10), "before")
        self.assertFalse(list(self.source.iterdir()))

    def test_old_bundle_does_not_discard_live_specs(self):
        bundle = backup.create_backup()
        self.create()
        with self.assertRaisesRegex(ValueError, "OpenSpec"):
            backup.restore_backup(bundle)
        self.assertTrue(self.external.is_dir())

    def test_lost_store_does_not_reinitialize(self):
        self.create()
        self.external.rename(self.root / "lost")
        with self.assertRaises(openspec.OpenSpecError):
            self.create()
        self.assertFalse(self.external.exists())

    def test_run_binds_only_selected_change_and_blocks_stale_review(self):
        from mcp_lab import orchestrator, delivery
        import sys
        self.create()
        artifact = (self.wid, "feature", "proposal")
        first = openspec.write_artifact(*artifact, "before")
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=t@example.org",
                            *args], cwd=self.source, timeout=10, check=True)
        git("init", "-q")
        git("commit", "-qm", "base", "--allow-empty")
        run = orchestrator.start_run(self.wid, "test", [sys.executable, "-c", "pass"], spec_change="feature")
        self.assertEqual(run["spec_revision"], first["spec_revision"])
        openspec.create_change(self.root, self.wid, "other", "unrelated")
        with patch.dict(os.environ, {"MCP_LAB_EXECUTION_MODE": "direct"}):
            verified = orchestrator.resume_run(run["id"], None, None, patch_content=(
                b"diff --git a/foo b/foo\nnew file mode 100644\n--- /dev/null\n+++ b/foo\n@@ -0,0 +1 @@\n+ok\n"
            ))
        self.assertEqual(verified["status"], "verified", verified)
        self.assertEqual(delivery.preview_run(run["id"])["spec_revision"], first["spec_revision"])
        openspec.write_artifact(*artifact, "after", expected_sha256=first["sha256"])
        with self.assertRaisesRegex(ValueError, "OpenSpec"):
            delivery.preview_run(run["id"])

    def test_backup_rejects_lost_private_tree(self):
        self.create()
        self.external.rename(self.root / "lost")
        with self.assertRaisesRegex(ValueError, "OpenSpec"):
            backup.create_backup()

    def test_backup_rejects_missing_history(self):
        self.create()
        (self.external / ".git" / "refs" / "heads" / "main").unlink()
        with self.assertRaisesRegex(ValueError, "OpenSpec"):
            backup.create_backup()

    def test_backup_rejects_uncommitted_spec_loss(self):
        self.create()
        (self.external / "openspec/changes/feature/.openspec.yaml").unlink()
        with self.assertRaisesRegex(ValueError, "history"):
            backup.create_backup()

    def test_legacy_run_cannot_bypass_new_private_history(self):
        self.create()
        with self.assertRaisesRegex(ValueError, "OpenSpec"):
            openspec.check_spec_evidence({"workspace_id": self.wid, "spec_change": "feature"})

    def test_local_and_external_conflict(self):
        self.create()
        (self.source / "openspec").mkdir()
        self.assertEqual(workspace_metadata.status(self.wid)["openspec"]["status"], "conflict")
        with self.assertRaises(openspec.OpenSpecError):
            openspec.list_items(self.root, self.wid)
        self.assertEqual(self.native.call_count, 1)

    def test_unsafe_parent_rejected(self):
        (self.state / "specs").symlink_to(self.source, target_is_directory=True)
        with self.assertRaises(openspec.OpenSpecError):
            self.create()
        self.assertFalse(list(self.source.iterdir()))
        self.native.assert_not_called()

    def test_failed_first_write_keeps_no_partial_tree(self):
        self.native.side_effect = None
        self.native.return_value = ProcessResult(1, "", "refused")
        with self.assertRaisesRegex(openspec.OpenSpecError, "refused"):
            self.create()
        self.assertFalse(self.external.exists())
