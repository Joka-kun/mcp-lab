from __future__ import annotations

import os
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from mcp_lab._process import ProcessResult, ProcessRunnerError
from mcp_lab.cli import main
from mcp_lab.openspec import (
    OpenSpecError,
    _MAX_ARCHIVE_SCAN_DEPTH,
    _MAX_ARCHIVE_SCAN_ENTRIES,
    _child_environment,
    _read_at,
    _run_native,
    _workspace_root,
    archive_change,
    create_change,
    instructions,
    list_items,
    read_artifact,
    show_item,
    validate_item,
    write_artifact,
)
from mcp_lab.state import register_workspace, resolve_workspace


class OpenSpecAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.workspace = self.root / "workspace"
        self.changes = self.workspace / "openspec" / "changes"
        self.specs = self.workspace / "openspec" / "specs"
        self.changes.mkdir(parents=True)
        self.specs.mkdir(parents=True)
        self.change = self.changes / "add-feature"
        self.change.mkdir()
        (self.change / ".openspec.yaml").write_text("schema: spec-driven\n", encoding="utf-8")
        self.binary = self.root / "openspec"
        self.binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.binary.chmod(0o755)
        self.project_root = self.root / "mcp-lab"
        self.project_root.mkdir()
        self.state_environment = patch.dict(
            os.environ,
            {"MCP_LAB_STATE_DIR": str(self.root / "state")},
            clear=False,
        )
        self.state_environment.start()
        self.addCleanup(self.state_environment.stop)
        self.registered = register_workspace("OpenSpec fixture", self.workspace)
        self.workspace_id = self.registered.id

    def tearDown(self):
        self.temporary.cleanup()

    @patch.dict(os.environ, {"PATH": "/tmp/untrusted-bin", "OPENAI_API_KEY": "must-not-leak"}, clear=True)
    def test_child_environment_uses_fixed_path_and_does_not_inherit_secrets(self):
        environment = _child_environment()
        self.assertEqual(environment["PATH"], os.defpath)
        self.assertNotIn("OPENAI_API_KEY", environment)

    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec._run_native")
    def test_list_uses_json_and_fixed_sort_arguments(self, run_native, install_status):
        install_status.return_value = self.binary
        run_native.return_value = ProcessResult(0, "{}", "")
        result = list_items(self.project_root, self.workspace_id, sort="name")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            run_native.call_args.args,
            (self.binary, ["list", "--json", "--sort", "name"]),
        )
        self.assertEqual(run_native.call_args.kwargs["cwd"], self.workspace.resolve())

    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec._run_native")
    def test_show_uses_fixed_json_noninteractive_arguments(self, run_native, install_status):
        install_status.return_value = self.binary
        run_native.return_value = ProcessResult(0, "{}", "")
        show_item(self.project_root, self.workspace_id, "add-feature", item_type="change")
        self.assertEqual(
            run_native.call_args.args[1],
            ["show", "add-feature", "--json", "--no-interactive", "--type", "change"],
        )

    @patch("mcp_lab.openspec._run_native")
    def test_cli_read_operations_require_registered_workspace_id(self, run_native):
        for command in (("list",), ("show", "add-feature"), ("validate", "add-feature")):
            with self.subTest(command=command), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["--root", str(self.project_root), "openspec", *command])
                self.assertEqual(raised.exception.code, 2)
        run_native.assert_not_called()

    @patch("mcp_lab.openspec.component_install_status")
    def test_unregistered_workspace_is_rejected_before_binary_lookup(self, install_status):
        with self.assertRaisesRegex(OpenSpecError, "workspace is not registered"):
            list_items(self.project_root, "missing-workspace")
        install_status.assert_not_called()

    @patch("mcp_lab.openspec.component_install_status")
    def test_read_operations_reject_symlinked_changes_directory(self, install_status):
        original = self.changes.with_name("changes-original")
        self.changes.rename(original)
        outside = self.root / "outside-changes"
        outside.mkdir()
        self.changes.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "OpenSpec changes directory is unsafe"):
            list_items(self.project_root, self.workspace_id)
        install_status.assert_not_called()

    @patch("mcp_lab.openspec.component_install_status")
    def test_read_operations_reject_symlinked_specs_directory(self, install_status):
        original = self.specs.with_name("specs-original")
        self.specs.rename(original)
        outside = self.root / "outside-specs"
        outside.mkdir()
        self.specs.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "OpenSpec specs/ directory is unsafe"):
            list_items(self.project_root, self.workspace_id, specs=True)
        install_status.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_read_operations_reject_replaced_changes_directory_after_binary_lookup(self, install_status, run_native):
        def replace_changes(*args, **kwargs):
            original = self.changes.with_name("changes-original")
            self.changes.rename(original)
            self.changes.mkdir()
            return self.binary

        install_status.side_effect = replace_changes
        with self.assertRaisesRegex(OpenSpecError, "changed during binary lookup"):
            list_items(self.project_root, self.workspace_id)
        run_native.assert_not_called()

    def test_missing_openspec_directory_lists_empty(self):
        openspec_root = self.workspace / "openspec"
        openspec_root.rename(self.workspace / "openspec-original")
        self.assertEqual(list_items(self.project_root, self.workspace_id).stdout, '{"changes":[]}')

    def test_registered_workspace_replaced_by_symlink_is_rejected(self):
        moved = self.root / "workspace-original"
        self.workspace.rename(moved)
        self.workspace.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "path changed"):
            _workspace_root(self.workspace_id)

    def test_item_name_rejects_paths_and_option_injection(self):
        for value in ("../secret", "-y", "Feature_Name", "a/b", ""):
            with self.subTest(value=value), self.assertRaises(OpenSpecError):
                show_item(self.project_root, self.workspace_id, value)

    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec._run_native")
    def test_validate_is_strict_and_noninteractive(self, run_native, install_status):
        install_status.return_value = self.binary
        run_native.return_value = ProcessResult(0, "{}", "")
        validate_item(self.project_root, self.workspace_id, "add-feature")
        self.assertEqual(
            run_native.call_args.args[1],
            ["validate", "add-feature", "--strict", "--json", "--no-interactive"],
        )

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec.resolve_workspace")
    def test_archive_requires_confirmation_before_workspace_or_process_access(
        self, resolve_workspace, install_status, run_native
    ):
        with self.assertRaisesRegex(OpenSpecError, "pass --confirm"):
            archive_change(
                self.project_root,
                self.workspace_id,
                "add-feature",
                confirmed=False,
            )
        resolve_workspace.assert_not_called()
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    def test_cli_archive_without_confirm_stops_before_native_process(self, run_native):
        errors = StringIO()
        with redirect_stderr(errors):
            code = main(
                [
                    "--root",
                    str(self.project_root),
                    "openspec",
                    "archive",
                    "add-feature",
                    "--workspace-id",
                    self.workspace_id,
                ]
            )
        self.assertEqual(code, 2)
        self.assertIn("--confirm", errors.getvalue())
        run_native.assert_not_called()

    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec._run_native")
    def test_archive_uses_native_yes_only_after_explicit_confirmation(self, run_native, install_status):
        install_status.return_value = self.binary
        run_native.return_value = ProcessResult(0, "archived", "")
        result = archive_change(
            self.project_root,
            self.workspace_id,
            "add-feature",
            confirmed=True,
        )
        self.assertEqual(result.stdout, "archived")
        self.assertEqual(run_native.call_args.args[1], ["archive", "add-feature", "--yes"])
        self.assertEqual(run_native.call_args.kwargs["timeout_seconds"], 120)

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_symlinked_change(self, install_status, run_native):
        self.change.rename(self.root / "original-change")
        outside = self.root / "outside"
        outside.mkdir()
        self.change.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "does not exist|unsafe"):
            archive_change(
                self.project_root,
                self.workspace_id,
                "add-feature",
                confirmed=True,
            )
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_symlinked_archive_directory(self, install_status, run_native):
        outside = self.root / "outside-archive"
        outside.mkdir()
        (self.workspace / "openspec" / "changes" / "archive").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "archive/ destination is unsafe"):
            archive_change(self.project_root, self.workspace_id, "add-feature", confirmed=True)
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_symlinked_spec_destination_directory(self, install_status, run_native):
        source = self.change / "specs" / "capability"
        source.mkdir(parents=True)
        (source / "spec.md").write_text("# Capability\\n", encoding="utf-8")
        outside = self.root / "outside-specs"
        outside.mkdir()
        destination = self.workspace / "openspec" / "specs"
        (destination / "capability").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "destination spec directory is not a real directory"):
            archive_change(self.project_root, self.workspace_id, "add-feature", confirmed=True)
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_hardlinked_spec_destination_file(self, install_status, run_native):
        source = self.change / "specs" / "capability"
        source.mkdir(parents=True)
        (source / "spec.md").write_text("# Capability\\n", encoding="utf-8")
        destination = self.workspace / "openspec" / "specs" / "capability"
        destination.mkdir(parents=True)
        outside = self.root / "outside-spec.md"
        outside.write_text("# External\\n", encoding="utf-8")
        os.link(outside, destination / "spec.md")
        with self.assertRaisesRegex(OpenSpecError, "not a private regular file"):
            archive_change(self.project_root, self.workspace_id, "add-feature", confirmed=True)
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_hardlinked_source_spec_file(self, install_status, run_native):
        source = self.change / "specs" / "capability"
        source.mkdir(parents=True)
        external = self.root / "external-source.md"
        external.write_text("# External\\n", encoding="utf-8")
        os.link(external, source / "spec.md")
        with self.assertRaisesRegex(OpenSpecError, "source spec file is hard-linked"):
            archive_change(self.project_root, self.workspace_id, "add-feature", confirmed=True)
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_symlinked_source_spec_tree(self, install_status, run_native):
        outside = self.root / "outside-source-specs"
        outside.mkdir()
        (self.change / "specs").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "change specs/ tree is unsafe"):
            archive_change(self.project_root, self.workspace_id, "add-feature", confirmed=True)
        install_status.assert_not_called()
        run_native.assert_not_called()

    def test_archive_rejects_stale_directory_entry_type(self):
        from mcp_lab.openspec import _archive_target_identity

        source = self.change / "specs"
        source.mkdir()
        link = source / "spec.md"
        link.symlink_to(self.root / "missing")
        entry = Mock()
        entry.name = link.name
        entry.path = str(link)
        entry.is_symlink.return_value = False
        entry.is_dir.return_value = False
        entry.is_file.return_value = True
        entry.stat.return_value = link.lstat()
        with patch("mcp_lab.openspec.os.scandir") as scan:
            scan.return_value.__enter__.return_value = [entry]
            with self.assertRaisesRegex(OpenSpecError, "tree contains a symlink"):
                _archive_target_identity(self.workspace, "add-feature")
        entry.stat.assert_called_once_with(follow_symlinks=False)
        entry.is_file.assert_not_called()

    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec._run_native")
    def test_archive_rejects_delta_tree_over_entry_limit_before_binary_lookup(
        self, run_native, install_status
    ):
        source = self.change / "specs"
        source.mkdir()
        for index in range(_MAX_ARCHIVE_SCAN_ENTRIES + 1):
            (source / f"spec-{index}.md").touch()

        with self.assertRaisesRegex(
            OpenSpecError,
            f"exceeds the {_MAX_ARCHIVE_SCAN_ENTRIES}-entry safety limit",
        ):
            archive_change(
                self.project_root,
                self.workspace_id,
                "add-feature",
                confirmed=True,
            )
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec._run_native")
    def test_archive_rejects_delta_tree_over_depth_limit_before_binary_lookup(
        self, run_native, install_status
    ):
        source = self.change / "specs"
        current_dir = source
        for _ in range(_MAX_ARCHIVE_SCAN_DEPTH + 1):
            current_dir = current_dir / "d"
            current_dir.mkdir(parents=True)
        (current_dir / "spec.md").touch()

        with self.assertRaisesRegex(
            OpenSpecError,
            f"exceeds the {_MAX_ARCHIVE_SCAN_DEPTH}-level depth limit",
        ):
            archive_change(
                self.project_root,
                self.workspace_id,
                "add-feature",
                confirmed=True,
            )
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec.resolve_workspace", wraps=resolve_workspace)
    def test_archive_resolves_registered_workspace_once(self, resolver, install_status, run_native):
        install_status.return_value = self.binary
        run_native.return_value = ProcessResult(0, "archived", "")
        archive_change(
            self.project_root,
            self.workspace_id,
            "add-feature",
            confirmed=True,
        )
        resolver.assert_called_once_with(self.workspace_id)

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_revalidates_change_after_binary_lookup(self, install_status, run_native):
        original = self.root / "original-change"
        outside = self.root / "outside-change"
        outside.mkdir()
        def replace_change(*args, **kwargs):
            self.change.rename(original)
            self.change.symlink_to(outside, target_is_directory=True)
            return self.binary
        install_status.side_effect = replace_change
        with self.assertRaisesRegex(OpenSpecError, "active OpenSpec change add-feature is missing or unsafe"):
            archive_change(self.project_root, self.workspace_id, "add-feature", confirmed=True)
        install_status.assert_called_once()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_replaced_real_change_directory_after_binary_lookup(self, install_status, run_native):
        original = self.root / "original-change"
        def replace_change(*args, **kwargs):
            self.change.rename(original)
            self.change.mkdir()
            return self.binary
        install_status.side_effect = replace_change
        with self.assertRaisesRegex(OpenSpecError, "changed during binary lookup"):
            archive_change(self.project_root, self.workspace_id, "add-feature", confirmed=True)
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_replaced_regular_spec_target_after_binary_lookup(self, install_status, run_native):
        source = self.change / "specs" / "capability"
        source.mkdir(parents=True)
        (source / "spec.md").write_text("# Capability\\n", encoding="utf-8")
        destination = self.workspace / "openspec" / "specs" / "capability"
        destination.mkdir(parents=True)
        target = destination / "spec.md"
        target.write_text("# Existing\\n", encoding="utf-8")
        def replace_target(*args, **kwargs):
            target.unlink()
            target.write_text("# Replaced\\n", encoding="utf-8")
            return self.binary
        install_status.side_effect = replace_target
        with self.assertRaisesRegex(OpenSpecError, "changed during binary lookup"):
            archive_change(self.project_root, self.workspace_id, "add-feature", confirmed=True)
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_rewritten_regular_spec_target_after_binary_lookup(self, install_status, run_native):
        # Filesystems may reuse the inode of a replaced file, so the fingerprint
        # must also detect an in-place rewrite that keeps the same inode.
        source = self.change / "specs" / "capability"
        source.mkdir(parents=True)
        (source / "spec.md").write_text("# Capability\\n", encoding="utf-8")
        destination = self.workspace / "openspec" / "specs" / "capability"
        destination.mkdir(parents=True)
        target = destination / "spec.md"
        target.write_text("# Existing\\n", encoding="utf-8")
        def rewrite_target(*args, **kwargs):
            target.write_text("# Rewritten in place\\n", encoding="utf-8")
            return self.binary
        install_status.side_effect = rewrite_target
        with self.assertRaisesRegex(OpenSpecError, "changed during binary lookup"):
            archive_change(self.project_root, self.workspace_id, "add-feature", confirmed=True)
        run_native.assert_not_called()

    @patch("mcp_lab.openspec.run_bounded_process")
    def test_artifact_create_read_update_uses_sha256_compare_and_swap(self, run_process):
        created = write_artifact(
            self.workspace_id, "add-feature", "proposal",
            "# Proposal\n\nInitial content.\n",
        )
        self.assertEqual(created["status"], "created")
        read = read_artifact(self.workspace_id, "add-feature", "proposal")
        self.assertEqual(read["content"], "# Proposal\n\nInitial content.\n")
        updated = write_artifact(
            self.workspace_id, "add-feature", "proposal",
            "# Proposal\n\nUpdated content.\n",
            expected_sha256=read["sha256"],
        )
        self.assertEqual(updated["status"], "updated")
        with self.assertRaisesRegex(OpenSpecError, "changed"):
            write_artifact(
                self.workspace_id, "add-feature", "proposal",
                "# Proposal\n\nStale overwrite.\n",
                expected_sha256=read["sha256"],
            )

    def test_artifact_writer_rejects_nul_and_change_summary_allows_newlines(self):
        with self.assertRaisesRegex(OpenSpecError, "NUL"):
            write_artifact(
                self.workspace_id, "add-feature", "proposal",
                "invalid\0content",
            )

        def create(*args, **kwargs):
            change_dir = self.changes / "multiline-summary"
            change_dir.mkdir()
            (change_dir / ".openspec.yaml").write_text("schema: spec-driven\n", encoding="utf-8")
            return ProcessResult(0, "created", "")
        with patch("mcp_lab.openspec._run", side_effect=create):
            result = create_change(
                self.project_root, self.workspace_id, "multiline-summary",
                "First line\nSecond line\twith detail",
            )
        self.assertTrue(result["created"])

    def test_spec_delta_write_creates_only_allowlisted_subdirectories(self):
        result = write_artifact(
            self.workspace_id, "add-feature", "spec_delta",
            "## ADDED Requirements\n\n### Requirement: Example\n",
            capability="example-capability",
        )
        self.assertTrue(result["path"].endswith("specs/example-capability/spec.md"))
        read = read_artifact(
            self.workspace_id, "add-feature", "spec_delta",
            capability="example-capability",
        )
        self.assertEqual(read["sha256"], result["sha256"])

    def _replace_after_metadata(self, parent_fd, filename):
        data = _read_at(parent_fd, filename)
        if filename == ".openspec.yaml":
            self.change.rename(self.changes / "original")
            self.change.mkdir()
            (self.change / "proposal.md").write_bytes(b"replacement")
        return data

    def test_artifact_read_stays_in_the_validated_change_directory(self):
        (self.change / "proposal.md").write_bytes(b"original\r\n")
        with patch("mcp_lab.openspec._read_at", side_effect=self._replace_after_metadata):
            result = read_artifact(self.workspace_id, "add-feature", "proposal")
        self.assertEqual(result["content"], "original\r\n")
        with self.assertRaisesRegex(OpenSpecError, "not a native OpenSpec change"):
            read_artifact(self.workspace_id, "add-feature", "proposal")

    def test_spec_delta_write_rejects_renamed_change_before_creating_directories(self):
        with patch("mcp_lab.openspec._read_at", side_effect=self._replace_after_metadata):
            with self.assertRaisesRegex(OpenSpecError, "directory changed"):
                write_artifact(self.workspace_id, "add-feature", "spec_delta", "delta", capability="example")
        self.assertFalse((self.change / "specs").exists())
        self.assertFalse((self.changes / "original" / "specs").exists())

    def test_artifact_write_rejects_parent_replaced_after_staging(self):
        moved = self.changes / "original"

        def move_change(_fd):
            if not moved.exists():
                self.change.rename(moved)
                self.change.mkdir()

        with patch("mcp_lab.openspec.os.fsync", side_effect=move_change):
            with self.assertRaisesRegex(OpenSpecError, "directory changed"):
                write_artifact(self.workspace_id, "add-feature", "proposal", "content")
        self.assertEqual(list(self.change.iterdir()), [])
        self.assertEqual(list(moved.iterdir()), [moved / ".openspec.yaml"])

    def test_spec_delta_write_validates_change_before_creating_directories(self):
        (self.change / ".openspec.yaml").unlink()
        with self.assertRaisesRegex(OpenSpecError, "not a native OpenSpec change"):
            write_artifact(self.workspace_id, "add-feature", "spec_delta", "delta", capability="example")
        self.assertFalse((self.change / "specs").exists())

    def test_artifact_reader_rejects_hardlinks_and_oversized_files(self):
        outside = self.root / "shared.md"
        outside.write_text("shared content\n", encoding="utf-8")
        (self.change / "proposal.md").hardlink_to(outside)
        with self.assertRaisesRegex(OpenSpecError, "regular file"):
            read_artifact(self.workspace_id, "add-feature", "proposal")

        target = self.change / "proposal.md"
        target.unlink()
        target.write_text("x" * (256 * 1024 + 1), encoding="utf-8")
        with self.assertRaisesRegex(OpenSpecError, "256 KiB"):
            read_artifact(self.workspace_id, "add-feature", "proposal")
        with self.assertRaisesRegex(OpenSpecError, "256 KiB"):
            write_artifact(
                self.workspace_id, "add-feature", "proposal",
                "x" * (256 * 1024 + 1),
            )

    def test_artifact_reader_rejects_fifo_without_blocking(self):
        os.mkfifo(self.change / "proposal.md")
        with self.assertRaisesRegex(OpenSpecError, "regular file"):
            read_artifact(self.workspace_id, "add-feature", "proposal")

    def test_artifact_reader_and_writer_reject_symlinks_and_traversal(self):
        outside = self.root / "outside.md"
        outside.write_text("outside\n", encoding="utf-8")
        target = self.change / "proposal.md"
        target.symlink_to(outside)
        with self.assertRaisesRegex(OpenSpecError, "symlink"):
            read_artifact(self.workspace_id, "add-feature", "proposal")
        with self.assertRaisesRegex(OpenSpecError, "symlink"):
            write_artifact(
                self.workspace_id, "add-feature", "proposal",
                "overwrite\n",
            )
        with self.assertRaises(OpenSpecError):
            write_artifact(
                self.workspace_id, "add-feature", "spec_delta",
                "bad\n", capability="../outside",
            )

    @patch("mcp_lab.openspec._run")
    def test_create_change_uses_fixed_native_new_change_arguments(self, run_native):
        def create(*args, **kwargs):
            change_dir = self.changes / "new-agent-change"
            change_dir.mkdir()
            (change_dir / ".openspec.yaml").write_text("schema: spec-driven\n", encoding="utf-8")
            return ProcessResult(0, "created", "")
        run_native.side_effect = create
        result = create_change(
            self.project_root, self.workspace_id, "new-agent-change",
            "Expose autonomous ChatGPT authoring",
        )
        self.assertTrue(result["created"])
        self.assertEqual(
            run_native.call_args.args[2],
            ["new", "change", "new-agent-change", "--goal", "Expose autonomous ChatGPT authoring"],
        )

    @patch("mcp_lab.openspec._run")
    def test_instructions_uses_pinned_noninteractive_json_contract(self, run_native):
        run_native.return_value = ProcessResult(0, "{}", "")
        instructions(
            self.project_root, self.workspace_id, "proposal", change="add-feature",
        )
        self.assertEqual(
            run_native.call_args.args[2],
            ["instructions", "proposal", "--json", "--change", "add-feature"],
        )

    @patch("mcp_lab.openspec.run_bounded_process")
    def test_native_runner_returns_the_shared_process_result(self, run_process):
        expected = ProcessResult(0, "listed", "")
        run_process.return_value = expected
        result = _run_native(self.binary, ["list", "--json"], cwd=self.workspace,
                             environment={"PATH": os.environ.get("PATH", "")})
        self.assertIs(result, expected)
        run_process.assert_called_once()

    @patch("mcp_lab.openspec.run_bounded_process")
    def test_native_runner_maps_timeout_to_domain_error(self, run_process):
        run_process.side_effect = ProcessRunnerError("timed out after 0.1s", kind="timeout")
        with self.assertRaisesRegex(OpenSpecError, "exceeded 0.1s deadline"):
            _run_native(self.binary, ["validate", "add-feature"], cwd=self.workspace,
                        environment={}, timeout_seconds=0.1)

    @patch("mcp_lab.openspec.run_bounded_process")
    def test_native_runner_maps_start_failure_to_domain_error(self, run_process):
        run_process.side_effect = ProcessRunnerError("could not start process", kind="start")
        with self.assertRaisesRegex(OpenSpecError, "could not start the pinned OpenSpec executable"):
            _run_native(self.binary, ["list"], cwd=self.workspace, environment={})

    @patch("mcp_lab.openspec.run_bounded_process")
    def test_native_runner_maps_output_limit_to_domain_error(self, run_process):
        run_process.side_effect = ProcessRunnerError("total output limit exceeded", kind="output_limit")
        with self.assertRaisesRegex(OpenSpecError, "1000000-byte output limit"):
            _run_native(self.binary, ["list"], cwd=self.workspace, environment={})



if __name__ == "__main__":
    unittest.main()
