from __future__ import annotations

import os
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import tempfile
import unittest
import sys
from unittest.mock import patch

from mcp_lab.cli import main
from mcp_lab._process import ProcessResult
from mcp_lab.openspec import (
    OpenSpecError,
    _run_native,
    _workspace_root,
    archive_change,
    list_items,
    show_item,
    validate_item,
)
from mcp_lab.state import register_workspace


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

    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec._run_native")
    def test_list_rejects_symlinked_specs_directory(self, run_native, install_status):
        outside = self.root / "outside-specs"
        outside.mkdir()
        specs = self.workspace / "openspec" / "specs"
        specs.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "OpenSpec specs directory"):
            list_items(self.project_root, self.workspace_id)
        install_status.assert_not_called()
        run_native.assert_not_called()

    @patch("mcp_lab.openspec.component_install_status")
    @patch("mcp_lab.openspec._run_native")
    def test_archive_rejects_symlinked_archive_directory(self, run_native, install_status):
        outside = self.root / "outside-archive"
        outside.mkdir()
        archive = self.workspace / "openspec" / "changes" / "archive"
        archive.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(OpenSpecError, "OpenSpec archive directory"):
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
    def test_archive_rejects_workspace_replaced_by_real_directory_during_binary_lookup(
        self, run_native, install_status
    ):
        moved = self.root / "workspace-original"

        def replace_workspace(*args, **kwargs):
            self.workspace.rename(moved)
            (self.workspace / "openspec" / "changes" / "add-feature").mkdir(parents=True)
            return self.binary

        install_status.side_effect = replace_workspace
        with self.assertRaisesRegex(OpenSpecError, "replaced during executable resolution"):
            archive_change(
                self.project_root,
                self.workspace_id,
                "add-feature",
                confirmed=True,
            )
        run_native.assert_not_called()

    def test_native_runner_returns_shared_process_result(self):
        result = _run_native(
            Path(sys.executable),
            ["-c", "import sys; print('out'); print('err', file=sys.stderr)"],
            cwd=self.root,
            environment={"PATH": os.environ.get("PATH", "")},
            timeout_seconds=3,
            max_output_bytes=1024,
        )
        self.assertIsInstance(result, ProcessResult)
        self.assertEqual(result.stdout, "out\\n")
        self.assertEqual(result.stderr, "err\\n")

    def test_native_runner_maps_output_limit_to_domain_error(self):
        with self.assertRaisesRegex(OpenSpecError, "output limit"):
            _run_native(
                Path(sys.executable),
                ["-c", "print('x' * 1000)"],
                cwd=self.root,
                environment={"PATH": os.environ.get("PATH", "")},
                timeout_seconds=3,
                max_output_bytes=100,
            )

    def test_native_runner_maps_timeout_to_domain_error(self):
        with self.assertRaisesRegex(OpenSpecError, "deadline"):
            _run_native(
                Path(sys.executable),
                ["-c", "import time; time.sleep(2)"],
                cwd=self.root,
                environment={"PATH": os.environ.get("PATH", "")},
                timeout_seconds=0.1,
                max_output_bytes=1024,
            )

    @patch("mcp_lab.openspec._run_native")
    @patch("mcp_lab.openspec.component_install_status")
    def test_archive_revalidates_change_after_binary_lookup(self, install_status, run_native):
        outside = self.root / "outside"
        outside.mkdir()

        def replace_change_after_binary_lookup(*args, **kwargs):
            self.change.rmdir()
            self.change.symlink_to(outside, target_is_directory=True)
            return self.binary

        install_status.side_effect = replace_change_after_binary_lookup
        with self.assertRaisesRegex(OpenSpecError, "active OpenSpec change"):
            archive_change(
                self.project_root,
                self.workspace_id,
                "add-feature",
                confirmed=True,
            )
        run_native.assert_not_called()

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
                self.workspace_id,
                "add-feature",
                confirmed=True,
            )
        install_status.assert_not_called()
        run_native.assert_not_called()



if __name__ == "__main__":
    unittest.main()
