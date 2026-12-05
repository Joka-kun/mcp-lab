from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.server import lab_status_snapshot


class LabStatusSnapshotTests(unittest.TestCase):
    def test_status_snapshot_labels_component_integrity_as_not_checked(self):
        root = Path("/tmp/mcp-lab-status-test")
        components = [
            {
                "qualification": "pending",
                "installed": False,
                "installation_model": "project-local",
            }
        ]
        with (
            patch("mcp_lab.status.current_project_root", return_value=root),
            patch("mcp_lab.status.component_inventory", return_value=components) as inventory,
            patch("mcp_lab.status.list_workspaces", return_value=[]),
        ):
            status = lab_status_snapshot()

        self.assertEqual(status.component_integrity_status, "not_checked")
        inventory.assert_called_once_with(root, verify_integrity=False)


if __name__ == "__main__":
    unittest.main()
