from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import workspace_metadata
from mcp_lab.state import register_workspace


class WorkspaceMetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.workspace = self.root / "project"
        self.workspace.mkdir()
        self.state = self.root / "state"
        env = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        self.wid = register_workspace("metadata fixture", self.workspace).id

    def snapshot(self):
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))

    def local_beads(self):
        local = self.workspace / ".beads"
        (local / "embeddeddolt").mkdir(parents=True)
        (local / "config.yaml").write_text("issue-prefix: fixture\n")
        return local

    def openspec(self):
        spec = self.workspace / "openspec"
        (spec / "changes").mkdir(parents=True)
        (spec / "specs").mkdir()
        return spec

    def test_missing_is_read_only_and_does_not_initialize(self):
        before = self.snapshot()
        result = workspace_metadata.status(self.wid)
        self.assertEqual(result["beads"]["status"], "missing")
        self.assertEqual(result["openspec"]["status"], "missing")
        self.assertEqual(self.snapshot(), before)

    def test_local_beads_and_openspec_ready(self):
        self.local_beads()
        self.openspec()
        result = workspace_metadata.status(self.wid)
        self.assertEqual(result["beads"]["location"], "workspace")
        self.assertEqual(result["beads"]["status"], "ready")
        self.assertEqual(result["openspec"]["status"], "ready")

    def test_openspec_checks_each_child_read_access_once(self):
        spec = self.openspec()
        real_lstat = Path.lstat
        real_access = os.access
        with (
            patch.object(Path, "lstat", autospec=True, side_effect=real_lstat) as lstat,
            patch.object(workspace_metadata.os, "access", side_effect=real_access) as access,
        ):
            result = workspace_metadata._openspec(self.workspace)
        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["readable"])
        for child in (spec / "changes", spec / "specs"):
            self.assertEqual(lstat.call_args_list.count(unittest.mock.call(child)), 1)
            self.assertEqual(access.call_args_list.count(
                unittest.mock.call(child, os.R_OK | os.X_OK)), 1)
            self.assertEqual(access.call_args_list.count(
                unittest.mock.call(child, os.W_OK)), 1)

    def test_openspec_read_and_write_denials_are_distinct(self):
        spec = self.openspec()
        real_access = os.access
        child = spec / "changes"
        for denied_mode, readable in ((os.W_OK, True), (os.R_OK | os.X_OK, False)):
            with self.subTest(denied_mode=denied_mode), patch.object(
                workspace_metadata.os, "access", side_effect=lambda p, mode:
                False if Path(p) == child and mode == denied_mode else real_access(p, mode)
            ):
                result = workspace_metadata._openspec(self.workspace)
                self.assertEqual(result["status"], "permission_denied")
                self.assertEqual(result["readable"], readable)
        with patch.object(workspace_metadata.os, "statvfs", side_effect=OSError):
            result = workspace_metadata._openspec(self.workspace)
        self.assertEqual(result["status"], "unavailable")
        self.assertTrue(result["readable"])

    def test_openspec_child_symlink_is_unsafe_without_write_probe(self):
        spec = self.openspec()
        child = spec / "changes"
        child.rmdir()
        child.symlink_to(spec / "specs", target_is_directory=True)
        real_statvfs = os.statvfs
        with patch.object(workspace_metadata.os, "statvfs", side_effect=real_statvfs) as statvfs:
            result = workspace_metadata._openspec(self.workspace)
        self.assertEqual(result["status"], "unsafe")
        self.assertFalse(result["readable"])
        statvfs.assert_called_once_with(spec / "specs")

    def test_external_beads_is_supported(self):
        external = self.state / "beads" / self.wid
        (external / "embeddeddolt").mkdir(parents=True, mode=0o700)
        external.parent.chmod(0o700)
        (external / "config.yaml").write_text("issue-prefix: fixture\n")
        result = workspace_metadata.status(self.wid)
        self.assertEqual(result["beads"]["location"], "external")
        self.assertEqual(result["beads"]["status"], "ready")

    def test_two_stores_report_conflict_without_switching(self):
        self.local_beads()
        external = self.state / "beads" / self.wid
        external.mkdir(parents=True, mode=0o700)
        external.parent.chmod(0o700)
        result = workspace_metadata.status(self.wid)
        self.assertEqual(result["beads"]["status"], "conflict")
        self.assertEqual(result["beads"]["location"], "workspace")

    def test_symlink_is_not_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.workspace / ".beads").symlink_to(outside, target_is_directory=True)
        (self.workspace / "openspec").symlink_to(outside, target_is_directory=True)
        result = workspace_metadata.status(self.wid)
        self.assertEqual(result["beads"]["status"], "unsafe")
        self.assertEqual(result["openspec"]["status"], "unsafe")

    def test_read_only_mount_with_scoped_writable_dolt_and_gate(self):
        local = self.local_beads()
        gate = self.workspace / ".beads.gate.lock"
        gate.touch()
        (local / "embeddeddolt.gate.lock").touch()
        spec = self.openspec()
        original = os.statvfs
        class Mount:
            def __init__(self, flags):
                self.f_flag = flags
        readonly = {self.workspace, local, spec, spec / "changes", spec / "specs"}
        def statvfs(path):
            return Mount(os.ST_RDONLY if Path(path) in readonly else original(path).f_flag)
        with patch.object(workspace_metadata.os, "statvfs", side_effect=statvfs):
            result = workspace_metadata.status(self.wid)
        self.assertEqual(result["beads"]["status"], "ready")
        self.assertEqual(result["openspec"]["status"], "read_only")
        self.assertTrue(result["openspec"]["readable"])

    def test_dolt_read_only_blocks_even_readiness(self):
        local = self.local_beads()
        original = os.statvfs
        class Mount:
            f_flag = os.ST_RDONLY
        with patch.object(workspace_metadata.os, "statvfs", side_effect=lambda p:
                          Mount() if Path(p) == local / "embeddeddolt" else original(p)):
            result = workspace_metadata.status(self.wid)
        self.assertEqual(result["beads"]["status"], "read_only")

    def test_incomplete_and_permission_denied_distinct(self):
        local = self.workspace / ".beads"
        local.mkdir()
        self.assertEqual(workspace_metadata.status(self.wid)["beads"]["status"], "incomplete")
        real = os.access
        with patch.object(workspace_metadata.os, "access", side_effect=lambda p, mode:
                          False if Path(p) == local else real(p, mode)):
            self.assertEqual(workspace_metadata.status(self.wid)["beads"]["status"], "permission_denied")

    def test_external_store_symlink_is_unsafe_without_mutation(self):
        self.local_beads()
        outside = self.root / "outside"
        (outside / "embeddeddolt").mkdir(parents=True)
        (outside / "config.yaml").write_text("issue-prefix: fixture\n")
        external = self.state / "beads" / self.wid
        external.parent.mkdir(parents=True, mode=0o700)
        external.parent.chmod(0o700)
        external.symlink_to(outside, target_is_directory=True)
        before = self.snapshot()

        result = workspace_metadata.status(self.wid)

        self.assertEqual(result["beads"]["local"], "ready")
        self.assertEqual(result["beads"]["external"], "unsafe")
        self.assertEqual(result["beads"]["status"], "unsafe")
        self.assertNotEqual(result["beads"]["status"], "ready")
        self.assertEqual(self.snapshot(), before)

    def test_external_parent_symlink_is_unsafe(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.state / "beads").symlink_to(outside, target_is_directory=True)
        self.assertEqual(workspace_metadata.status(self.wid)["beads"]["status"], "unsafe")
