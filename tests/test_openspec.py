from __future__ import annotations

import os
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from mcp_lab._process import ProcessResult, ProcessRunnerError
from mcp_lab.cli import main
from mcp_lab.openspec import (
    OpenSpecError,
    _run_native,
    _workspace_root,
    archive_change,
    list_items,
    show_item,
    validate_item,
)


class OpenSpecAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.workspace = self.root / "workspace"
        (self.workspace / "openspec" / "changes").mkdir(parents=True)
        self.change = self.workspace / "openspec" / "changes" / "add-feature"
        self.change.mkdir()
        self.binary = self.root / "openspec"
        self.binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.binary.chmod(0o755)
        self.project_root = self.root / "mcp-lab"
        self.project_root.mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec._run_native")
    def test_list_uses_json_and_fixed_sort_arguments(self, run_native, install_status):
        install_status.return_value = self.binary
        run_native.return_value = ProcessResult(0, "{}", "")
        result = list_items(self.project_root, self.workspace, sort="name")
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
        show_item(self.project_root, self.workspace, "add-feature", item_type="change")
        self.assertEqual(
            run_native.call_args.args[1],
            ["show", "add-feature", "--json", "--no-interactive", "--type", "change"],
        )

    @patch("mcp_lab.openspec._run_native")
    def test_cli_read_operations_require_explicit_workspace(self, run_native):
        for command in (("list",), ("show", "add-feature"), ("validate", "add-feature")):
            with self.subTest(command=command), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["--root", str(self.project_root), "openspec", *command])
                self.assertEqual(raised.exception.code, 2)
        run_native.assert_not_called()

    def test_workspace_symlink_loop_is_rejected(self):
        loop = self.root / "workspace-loop"
        loop.symlink_to(loop)
        with self.assertRaisesRegex(OpenSpecError, "cannot be resolved safely"):
            _workspace_root(loop)

    def test_item_name_rejects_paths_and_option_injection(self):
        for value in ("../secret", "-y", "Feature_Name", "a/b", ""):
            with self.subTest(value=value), self.assertRaises(OpenSpecError):
                show_item(self.project_root, self.workspace, value)

    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec._run_native")
    def test_validate_is_strict_and_noninteractive(self, run_native, install_status):
        install_status.return_value = self.binary
        run_native.return_value = ProcessResult(0, "{}", "")
        validate_item(self.project_root, self.workspace, "add-feature")
        self.assertEqual(
            run_native.call_args.args[1],
            ["validate", "add-feature", "--strict", "--json", "--no-interactive"],
        )

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_requires_confirmation_before_launch(self, install_status, run_native):
        with self.assertRaisesRegex(OpenSpecError, "pass --confirm"):
            archive_change(
                self.project_root,
                self.workspace,
                "add-feature",
                confirmed=False,
            )
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    def test_cli_archive_without_confirm_stops_before_native_process(self, run_native):
        errors = StringIO()
        with patch.dict(os.environ, {}, clear=False), redirect_stderr(errors):
            code = main(
                [
                    "--root",
                    str(self.project_root),
                    "openspec",
                    "archive",
                    "add-feature",
                    "--workspace",
                    str(self.workspace),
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
            self.workspace,
            "add-feature",
            confirmed=True,
        )
        self.assertEqual(result.stdout, "archived")
        self.assertEqual(run_native.call_args.args[1], ["archive", "add-feature", "--yes"])
        self.assertEqual(run_native.call_args.kwargs["timeout_seconds"], 120)

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_symlinked_change(self, install_status, run_native):
        self.change.rmdir()
        outside = self.root / "outside"
        outside.mkdir()
        self.change.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "does not exist|unsafe"):
            archive_change(
                self.project_root,
                self.workspace,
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
        archive = self.workspace / "openspec" / "changes" / "archive"
        archive.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "archive/ destination is unsafe"):
            archive_change(
                self.project_root,
                self.workspace,
                "add-feature",
                confirmed=True,
            )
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
        destination.mkdir()
        (destination / "capability").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "destination spec directory is not a real directory"):
            archive_change(
                self.project_root,
                self.workspace,
                "add-feature",
                confirmed=True,
            )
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
            archive_change(
                self.project_root,
                self.workspace,
                "add-feature",
                confirmed=True,
            )
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_rejects_symlinked_source_spec_tree(self, install_status, run_native):
        outside = self.root / "outside-source-specs"
        outside.mkdir()
        (self.change / "specs").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "change specs/ tree is unsafe"):
            archive_change(
                self.project_root,
                self.workspace,
                "add-feature",
                confirmed=True,
            )
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_workspace_replaced_by_symlink_during_binary_lookup_is_rejected(self, install_status, run_native):
        replacement = self.root / "replacement"
        (replacement / "openspec" / "changes").mkdir(parents=True)
        original = self.root / "workspace-original"

        def replace_workspace(*args, **kwargs):
            self.workspace.rename(original)
            self.workspace.symlink_to(replacement, target_is_directory=True)
            return self.binary

        install_status.side_effect = replace_workspace
        with self.assertRaisesRegex(OpenSpecError, "workspace is missing or unsafe"):
            list_items(self.project_root, self.workspace)
        run_native.assert_not_called()

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_target_replaced_by_symlink_during_binary_lookup_is_rejected(self, install_status, run_native):
        outside = self.root / "outside-change"
        outside.mkdir()
        original = self.root / "original-change"

        def replace_change(*args, **kwargs):
            self.change.rename(original)
            self.change.symlink_to(outside, target_is_directory=True)
            return self.binary

        install_status.side_effect = replace_change
        with self.assertRaisesRegex(OpenSpecError, "active OpenSpec change add-feature is missing or unsafe"):
            archive_change(
                self.project_root,
                self.workspace,
                "add-feature",
                confirmed=True,
            )
        run_native.assert_not_called()

    @patch("mcp_lab.openspec.run_bounded_process")
    def test_native_runner_returns_the_shared_process_result(self, run_process):
        expected = ProcessResult(0, "listed", "")
        run_process.return_value = expected
        result = _run_native(
            self.binary,
            ["list", "--json"],
            cwd=self.workspace,
            environment={"PATH": os.environ.get("PATH", "")},
        )
        self.assertIs(result, expected)
        run_process.assert_called_once()

    @patch("mcp_lab.openspec.run_bounded_process")
    def test_native_runner_maps_timeout_to_domain_error(self, run_process):
        run_process.side_effect = ProcessRunnerError("timed out after 0.1s", kind="timeout")
        with self.assertRaisesRegex(OpenSpecError, "exceeded 0.1s deadline"):
            _run_native(
                self.binary,
                ["validate", "add-feature"],
                cwd=self.workspace,
                environment={},
                timeout_seconds=0.1,
            )

    @patch("mcp_lab.openspec.run_bounded_process")
    def test_native_runner_maps_start_failure_to_domain_error(self, run_process):
        run_process.side_effect = ProcessRunnerError("could not start process", kind="start")
        with self.assertRaisesRegex(OpenSpecError, "could not start the pinned OpenSpec executable"):
            _run_native(
                self.binary,
                ["list"],
                cwd=self.workspace,
                environment={},
            )

    @patch("mcp_lab.openspec.run_bounded_process")
    def test_native_runner_preserves_shared_output_limit_error(self, run_process):
        run_process.side_effect = ProcessRunnerError("total output limit exceeded", kind="output_limit")
        with self.assertRaisesRegex(OpenSpecError, "total output limit exceeded"):
            _run_native(
                self.binary,
                ["list"],
                cwd=self.workspace,
                environment={},
            )


if __name__ == "__main__":
    unittest.main()
