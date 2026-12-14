"""Regression tests for the layered host status and explained doctor findings."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import diagnostics
from mcp_lab.status import host_status_snapshot


def core_snapshot(*, profile: str = "qualified", integrity: str = "verified") -> dict:
    return {
        "state_status": "ready",
        "registered_workspace_count": 3,
        "workflow_queued_runs": 1,
        "workflow_running_runs": 0,
        "developer_profile_status": profile,
        "component_integrity_status": integrity,
        "developer_component_count": 4,
        "installed_developer_component_count": 3,
        "qualified_developer_component_count": 4,
        "agent_side_developer_component_count": 1,
    }


class HostStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="mcp-lab-status-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state_root = self.root / "state"
        self.state_root.mkdir()

    def _patch(self, *, core, running=False, owner="host"):
        return (
            patch("mcp_lab.status._probe_core", return_value=core),
            patch("mcp_lab.deploy.service_running", return_value=running),
            patch("mcp_lab.deploy.container_health", return_value="healthy"),
            patch("mcp_lab.deploy.state_root_from_env", return_value=self.state_root),
            patch("mcp_lab.deploy.read_env", return_value={}),
            patch("mcp_lab.deploy.container_owned_state", return_value=owner == "container"),
            patch("mcp_lab.diagnostics.host_snapshot", return_value={"docker_cli": True}),
        )

    def test_unreachable_core_is_not_reported_healthy(self):
        patchers = self._patch(core=None)
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        snapshot = host_status_snapshot(self.root)
        self.assertEqual(snapshot["core"]["status"], "unreachable")
        self.assertEqual(snapshot["mcp_connectivity"], "unreachable")
        self.assertEqual(snapshot["developer_components"]["profile_status"], "unknown")
        self.assertEqual(snapshot["developer_components"]["source"], "host")

    def test_container_profile_is_reported_from_the_live_container(self):
        patchers = self._patch(core=core_snapshot(), running=True, owner="container")
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        snapshot = host_status_snapshot(self.root)
        self.assertEqual(snapshot["core"]["status"], "healthy")
        self.assertEqual(snapshot["mcp_connectivity"], "connected")
        components = snapshot["developer_components"]
        self.assertEqual(components["source"], "container")
        self.assertEqual(components["profile_status"], "qualified")
        self.assertEqual(components["integrity_status"], "verified")
        self.assertEqual(snapshot["installation"]["state_root_owner"], "container")

    def test_agent_side_component_does_not_need_a_host_binary(self):
        # The container reports the agent-side Superpowers component through
        # qualification alone; the host view must not demand a binary for it.
        patchers = self._patch(core=core_snapshot(profile="qualified"), running=True)
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        snapshot = host_status_snapshot(self.root)
        self.assertEqual(snapshot["developer_components"]["agent_side_count"], 1)
        self.assertEqual(snapshot["developer_components"]["profile_status"], "qualified")


class DoctorTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="mcp-lab-doctor-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state_root = self.root / "state"
        self.state_root.mkdir()

    def _report(self, layered: dict) -> dict:
        layered = {"host": {"docker_cli": True}, **layered}
        with (
            patch("mcp_lab.diagnostics.host_snapshot") as duplicate_probe,
            patch("mcp_lab.diagnostics.build_identity", return_value={"git_sha": "x"}),
            patch("mcp_lab.status.host_status_snapshot", return_value=layered),
            patch("mcp_lab.status.deployment_present", return_value=True),
        ):
            report = diagnostics.doctor_report(self.root)
        duplicate_probe.assert_not_called()
        self.assertTrue(report["docker_cli"])
        return report

    def test_every_finding_explains_itself(self):
        layered = {
            "installation": {"status": "installed", "state_root_owner": "container"},
            "services": {
                "mcp": {"running": True, "health": "healthy"},
                "broker": {"running": True, "health": "healthy"},
            },
            "core": {"status": "healthy"},
            "mcp_connectivity": "connected",
            "developer_components": {"source": "container", "profile_status": "qualified", "integrity_status": "verified"},
        }
        report = self._report(layered)
        self.assertTrue(report["findings"])
        for finding in report["findings"]:
            for key in ("check", "where", "status", "detail", "real_problem", "action"):
                self.assertIn(key, finding)

    def test_container_owner_is_explained_as_not_a_fault(self):
        layered = {
            "installation": {"status": "installed", "state_root_owner": "container"},
            "services": {
                "mcp": {"running": True, "health": "healthy"},
                "broker": {"running": True, "health": "healthy"},
            },
            "core": {"status": "healthy"},
            "mcp_connectivity": "connected",
            "developer_components": {"source": "container", "profile_status": "qualified", "integrity_status": "verified"},
        }
        report = self._report(layered)
        owner = [f for f in report["findings"] if f["check"] == "state_root_owner"]
        self.assertTrue(owner)
        self.assertFalse(owner[0]["real_problem"])
        self.assertIn("chown", owner[0]["detail"])

    def test_running_broker_health_is_not_confused_with_process_state(self):
        for health, status, problem in (
            ("healthy", "ok", False),
            ("unhealthy", "warning", True),
            ("missing", "warning", True),
            ("starting", "warning", False),
            ("unknown", "warning", False),
        ):
            with self.subTest(health=health):
                report = self._report({
                    "installation": {"status": "installed", "state_root_owner": "host"},
                    "services": {
                        "mcp": {"running": True, "health": "healthy"},
                        "broker": {"running": True, "health": health},
                    },
                    "core": {"status": "healthy"},
                    "mcp_connectivity": "connected",
                    "developer_components": {
                        "source": "container", "profile_status": "qualified",
                        "integrity_status": "verified",
                    },
                })
                finding = next(f for f in report["findings"] if f["check"] == "service_broker")
                self.assertEqual(finding["status"], status)
                self.assertEqual(finding["real_problem"], problem)
                self.assertEqual(finding["action"] is None, status == "ok")

    def test_unreachable_core_is_a_warning_not_healthy(self):
        layered = {
            "installation": {"status": "installed", "state_root_owner": "container"},
            "services": {
                "mcp": {"running": False, "health": "missing"},
                "broker": {"running": False, "health": "missing"},
            },
            "core": {"status": "unreachable"},
            "mcp_connectivity": "unreachable",
            "developer_components": {"source": "host", "profile_status": "unknown", "note": "Core is unreachable"},
        }
        report = self._report(layered)
        core = [f for f in report["findings"] if f["check"] == "core_reachability"]
        self.assertTrue(core)
        self.assertEqual(core[0]["status"], "warning")
        self.assertTrue(core[0]["real_problem"])


if __name__ == "__main__":
    unittest.main()