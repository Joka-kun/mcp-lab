from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.status import MCP_INTERFACE_VERSION, lab_status_snapshot
from mcp_lab.state import _SCHEMA_VERSION
from mcp_lab.status import MCP_INTERFACE_VERSION, _developer_profile_status, lab_status_snapshot
from mcp_lab.state import _SCHEMA_VERSION
def component(*, installed: bool, qualification: str) -> dict[str, object]:
    return {"installed": installed, "qualification": qualification}


class DeveloperProfileStatusTests(unittest.TestCase):
    def test_profile_is_pending_without_component_evidence(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=False, qualification="pending"),
                component(installed=False, qualification="pending"),
            ]),
            "pending",
        )

    def test_partial_component_evidence_does_not_claim_profile_readiness(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=False, qualification="partial"),
                component(installed=False, qualification="pending"),
            ]),
            "partial",
        )

    def test_unqualified_install_is_partial(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=True, qualification="pending"),
            ]),
            "partial",
        )

    def test_profile_is_qualified_only_when_every_component_is_installed_and_qualified(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=True, qualification="qualified"),
                component(installed=True, qualification="qualified"),
            ]),
            "qualified",
        )

    def test_uninstalled_qualified_component_does_not_qualify_profile(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=False, qualification="qualified"),
            ]),
            "partial",
        )


class StatusSnapshotTests(unittest.TestCase):
    def test_snapshot_reports_versions_and_execution_accounting(self):
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(Path(temporary) / "state")}),
                patch("mcp_lab.state.count_workflow_runs", return_value=(2, 1)),
                patch("mcp_lab.resources.detected_capacity", return_value=5),
            ):
                snapshot = lab_status_snapshot()
        self.assertEqual(snapshot["schema_version"], _SCHEMA_VERSION)
        self.assertEqual(snapshot["mcp_interface_version"], MCP_INTERFACE_VERSION)
        self.assertEqual(snapshot["workflow_queued_runs"], 2)
        self.assertEqual(snapshot["workflow_running_runs"], 1)
        self.assertEqual(snapshot["worker_capacity"], 5)

    def test_snapshot_reports_unknown_counts_when_state_is_unavailable(self):
        with tempfile.TemporaryDirectory() as temporary:
            broken = Path(temporary) / "state"
            broken.write_text("not a directory")
            with (
                patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(broken)}),
                patch("mcp_lab.resources.detected_capacity", return_value=1),
            ):
                snapshot = lab_status_snapshot()
        self.assertEqual(snapshot["state_status"], "unavailable")
        self.assertIsNone(snapshot["workflow_queued_runs"])
        self.assertIsNone(snapshot["workflow_running_runs"])


if __name__ == "__main__":
    unittest.main()
