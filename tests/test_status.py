from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.build import stamp
from mcp_lab.state import _SCHEMA_VERSION, _database, register_workspace
from mcp_lab.status import (
    MCP_INTERFACE_VERSION,
    _developer_profile_status,
    lab_status_snapshot,
)


def component(*, installed: bool, qualification: str, model: str = "project-local") -> dict[str, object]:
    return {"installed": installed, "qualification": qualification, "installation_model": model}


def superpowers(*, qualification: str) -> dict[str, object]:
    # The agent-side component never reports installed=True by design.
    return {"installed": False, "qualification": qualification, "installation_model": "agent-side"}


class DeveloperProfileStatusTests(unittest.TestCase):
    def test_profile_is_pending_without_component_evidence(self):
        self.assertEqual(_developer_profile_status([], "verified"), "pending")
        self.assertEqual(
            _developer_profile_status([
                component(installed=False, qualification="pending"),
                superpowers(qualification="pending"),
            ], "not_checked"),
            "pending",
        )

    def test_partial_component_evidence_does_not_claim_profile_readiness(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=False, qualification="partial"),
                component(installed=False, qualification="pending"),
            ], "not_checked"),
            "partial",
        )

    def test_unqualified_install_is_partial(self):
        self.assertEqual(
            _developer_profile_status([component(installed=True, qualification="pending")], "verified"),
            "partial",
        )

    def test_agent_side_component_qualifies_profile_without_a_binary(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=True, qualification="qualified"),
                component(installed=True, qualification="qualified"),
                component(installed=True, qualification="qualified"),
                superpowers(qualification="qualified"),
            ], "verified"),
            "qualified",
        )

    def test_uninstalled_qualified_binary_component_does_not_qualify_profile(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=False, qualification="qualified"),
                superpowers(qualification="qualified"),
            ], "verified"),
            "partial",
        )

    def test_unqualified_agent_side_component_blocks_readiness(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=True, qualification="qualified"),
                superpowers(qualification="candidate"),
            ], "verified"),
            "partial",
        )

    def test_integrity_violation_or_unverified_state_blocks_readiness(self):
        for integrity in ("failed", "partial", "not_checked", ""):
            self.assertEqual(
                _developer_profile_status([
                    component(installed=True, qualification="qualified"),
                    superpowers(qualification="qualified"),
                ], integrity),
                "partial",
            )


class StatusSnapshotTests(unittest.TestCase):
    def test_snapshot_reports_versions_and_execution_accounting(self):
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(Path(temporary) / "state")}),
                patch("mcp_lab.resources.budget_slots", return_value=5),
            ):
                root = Path(temporary)
                project = root / "project"
                project.mkdir()
                register_workspace("project", project)
                with _database() as connection:
                    connection.executemany(
                        "INSERT INTO workflow_runs(id, status, payload) VALUES (?, ?, ?)",
                        [
                            ("legacy-queued", "queued", "{}"),
                            ("docker-queued", "queued", '{"worker_image":"worker"}'),
                            ("running", "running", "{}"),
                            ("verified", "verified", "{}"),
                            ("failed", "failed", "{}"),
                        ],
                    )
                snapshot = lab_status_snapshot()
        self.assertEqual(snapshot["schema_version"], _SCHEMA_VERSION)
        self.assertEqual(snapshot["mcp_interface_version"], MCP_INTERFACE_VERSION)
        self.assertEqual(snapshot["registered_workspace_count"], 1)
        self.assertEqual(snapshot["workflow_queued_runs"], 2)
        self.assertEqual(snapshot["workflow_running_runs"], 1)
        self.assertEqual(snapshot["worker_capacity"], 5)

    def test_snapshot_reports_unknown_counts_when_state_is_unavailable(self):
        with tempfile.TemporaryDirectory() as temporary:
            broken = Path(temporary) / "state"
            broken.write_text("not a directory")
            with (
                patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(broken)}),
                patch("mcp_lab.resources.budget_slots", return_value=1),
            ):
                snapshot = lab_status_snapshot()
        self.assertEqual(snapshot["state_status"], "unavailable")
        self.assertEqual(snapshot["registered_workspace_count"], 0)
        self.assertIsNone(snapshot["workflow_queued_runs"])
        self.assertIsNone(snapshot["workflow_running_runs"])


class BuildStampTests(unittest.TestCase):
    def _snapshot(self, temporary: str) -> dict:
        with (
            patch.dict(os.environ, {
                "MCP_LAB_STATE_DIR": str(Path(temporary) / "state"),
                "MCP_LAB_BUILD_STAMP": str(Path(temporary) / "build.json"),
            }),
            patch("mcp_lab.resources.budget_slots", return_value=1),
        ):
            return lab_status_snapshot()

    def test_snapshot_reports_the_stamped_build_sha(self):
        with tempfile.TemporaryDirectory() as temporary:
            (Path(temporary) / "build.json").write_text(json.dumps({
                "git_sha": "a" * 40, "image_id": "sha256:" + "b" * 64,
            }))
            snapshot = self._snapshot(temporary)
        self.assertEqual(snapshot["build_git_sha"], "a" * 40)

    def test_snapshot_reports_unknown_build_sha_without_a_stamp(self):
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self._snapshot(temporary)
        self.assertEqual(snapshot["build_git_sha"], "unknown")

    def test_invalid_stamp_fields_are_ignored(self):
        with tempfile.TemporaryDirectory() as temporary:
            (Path(temporary) / "build.json").write_text(json.dumps({
                "git_sha": "not-a-sha", "image_id": "nope",
            }))
            identity = None
            with patch.dict(os.environ, {"MCP_LAB_BUILD_STAMP": str(Path(temporary) / "build.json")}):
                identity = stamp()
        self.assertEqual(identity["git_sha"], "unknown")
        self.assertIsNone(identity["image_id"])
        self.assertEqual(identity["schema_version"], _SCHEMA_VERSION)
        self.assertEqual(identity["mcp_interface_version"], MCP_INTERFACE_VERSION)

    def test_fifo_stamp_is_rejected_without_waiting_for_a_writer(self):
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "build.json"
            os.mkfifo(path)
            source = Path(__file__).resolve().parents[1] / "src"
            result = subprocess.run(
                [sys.executable, "-c",
                 "import sys; sys.path.insert(0, sys.argv[1]); "
                 "from mcp_lab.build import stamp; print(stamp()['git_sha'])",
                 str(source)],
                env={**os.environ, "MCP_LAB_BUILD_STAMP": str(path)},
                capture_output=True, text=True, timeout=15, check=True,
            )
        self.assertEqual(result.stdout.strip(), "unknown")

    def test_stamp_read_is_bounded_and_invalid_json_is_ignored(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "build.json"
            valid = json.dumps({"git_sha": "a" * 64}).encode()
            with patch.dict(os.environ, {"MCP_LAB_BUILD_STAMP": str(path)}):
                for invalid in (
                    valid + b" " * 4096,
                    b'{"git_sha":"' + bytes([255]) + b'"}',
                    b"[" * 1500 + b"]" * 1500,
                ):
                    with self.subTest(length=len(invalid)):
                        path.write_bytes(invalid)
                        self.assertEqual(stamp()["git_sha"], "unknown")
                path.write_bytes(valid + b" " * (4096 - len(valid)))
                self.assertEqual(stamp()["git_sha"], "a" * 64)


class DeploymentPresentTests(unittest.TestCase):
    """The layered host view applies on the host, never inside the Core container."""

    def test_container_scope_reports_runtime_view_even_with_state_root(self):
        from mcp_lab.status import deployment_present
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / ".state"
            state_root.mkdir()
            with patch("mcp_lab.infrastructure._container_scope", return_value=True), \
                 patch("mcp_lab.deploy.state_root_from_env", return_value=state_root), \
                 patch.dict(os.environ, {"MCP_LAB_STATE_DIR": ""}):
                self.assertFalse(deployment_present(Path(temporary)))

    def test_host_with_state_root_reports_deployment_present(self):
        from mcp_lab.status import deployment_present
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / ".state"
            state_root.mkdir()
            with patch("mcp_lab.infrastructure._container_scope", return_value=False), \
                 patch("mcp_lab.deploy.state_root_from_env", return_value=state_root), \
                 patch.dict(os.environ, {"MCP_LAB_STATE_DIR": ""}):
                self.assertTrue(deployment_present(Path(temporary)))

    def test_registry_inside_the_deployment_root_reports_deployment_present(self):
        from mcp_lab.status import deployment_present
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / ".state"
            registry = state_root / "registry"
            registry.mkdir(parents=True)
            with patch("mcp_lab.infrastructure._container_scope", return_value=False), \
                 patch("mcp_lab.deploy.state_root_from_env", return_value=state_root), \
                 patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(registry)}):
                self.assertTrue(deployment_present(Path(temporary)))

    def test_host_without_state_root_reports_not_present(self):
        from mcp_lab.status import deployment_present
        with tempfile.TemporaryDirectory() as temporary:
            with patch("mcp_lab.infrastructure._container_scope", return_value=False), \
                 patch("mcp_lab.deploy.state_root_from_env", return_value=Path(temporary) / "missing"), \
                 patch.dict(os.environ, {"MCP_LAB_STATE_DIR": ""}):
                self.assertFalse(deployment_present(Path(temporary)))

    def test_registry_outside_the_deployment_root_is_not_a_deployment(self):
        """A hermetic run must not be mistaken for the deployed stack."""
        from mcp_lab.status import deployment_present
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / ".state"
            state_root.mkdir()
            with tempfile.TemporaryDirectory() as hermetic:
                with patch("mcp_lab.infrastructure._container_scope", return_value=False), \
                     patch("mcp_lab.deploy.state_root_from_env", return_value=state_root), \
                     patch.dict(os.environ, {"MCP_LAB_STATE_DIR": hermetic}):
                    self.assertFalse(deployment_present(Path(temporary)))


class CodebaseMemorySummaryTests(unittest.TestCase):
    """The host status degrades gracefully on a container-owned state root."""

    def test_unreadable_state_root_reports_unknown_without_raising(self):
        from mcp_lab.status import _codebase_memory_summary
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(Path, "is_dir", side_effect=PermissionError(13, "Permission denied")):
                summary = _codebase_memory_summary(Path(temporary))
        self.assertEqual(summary, {"state_present": None, "receipt_count": None})

    def test_missing_state_reports_absent(self):
        from mcp_lab.status import _codebase_memory_summary
        with tempfile.TemporaryDirectory() as temporary:
            self.assertEqual(
                _codebase_memory_summary(Path(temporary)),
                {"state_present": False, "receipt_count": 0},
            )

    def test_counts_only_files_without_restatting_each_path_and_refreshes(self):
        from mcp_lab.status import _codebase_memory_summary
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            receipts = root / "codebase-memory" / "receipts"
            receipts.mkdir(parents=True)
            (receipts / "receipt.json").write_text("{}")
            (receipts / "directory").mkdir()
            with patch.object(Path, "is_file", side_effect=AssertionError("unexpected per-entry path probe")):
                self.assertEqual(
                    _codebase_memory_summary(root),
                    {"state_present": True, "receipt_count": 1},
                )
                (receipts / "another.json").write_text("{}")
                self.assertEqual(_codebase_memory_summary(root)["receipt_count"], 2)

    def test_receipt_links_keep_path_is_file_semantics(self):
        from mcp_lab.status import _codebase_memory_summary
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            receipts = root / "codebase-memory" / "receipts"
            receipts.mkdir(parents=True)
            (root / "file").touch()
            (receipts / "file-link").symlink_to(root / "file")
            (receipts / "directory-link").symlink_to(root)
            (receipts / "dangling").symlink_to(root / "missing")
            (receipts / "cycle").symlink_to("cycle")
            self.assertEqual(
                _codebase_memory_summary(root),
                {"state_present": True, "receipt_count": 1},
            )

    def test_unsearchable_receipts_do_not_derive_a_count_from_directory_entries(self):
        from mcp_lab.status import _codebase_memory_summary
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            receipts = root / "codebase-memory" / "receipts"
            receipts.mkdir(parents=True)
            (receipts / "receipt.json").touch()
            with (
                patch("mcp_lab.status.os.access", return_value=False),
                patch.object(Path, "is_file", side_effect=PermissionError(13, "Permission denied")),
            ):
                self.assertEqual(_codebase_memory_summary(root), {"state_present": True, "receipt_count": None})

    def test_unreadable_receipts_preserve_known_presence(self):
        from mcp_lab.status import _codebase_memory_summary
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "codebase-memory" / "receipts").mkdir(parents=True)
            with patch("mcp_lab.status.os.scandir", side_effect=PermissionError(13, "Permission denied")):
                self.assertEqual(
                    _codebase_memory_summary(root),
                    {"state_present": True, "receipt_count": None},
                )

if __name__ == "__main__":
    unittest.main()
