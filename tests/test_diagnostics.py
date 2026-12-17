"""Regression tests for the layered host status and explained doctor findings."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from mcp_lab import deploy, diagnostics
from mcp_lab._process import ProcessResult, ProcessRunnerError
from mcp_lab.cli import main
from mcp_lab.status import host_status_snapshot


def core_snapshot() -> dict:
    return {
        "state_status": "ready",
        "registered_workspace_count": 3,
        "workflow_queued_runs": 1,
        "workflow_running_runs": 0,
        "developer_profile_status": "qualified",
        "component_integrity_status": "verified",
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
        self.state_root.mkdir(mode=0o700)
        (self.root / ".env").write_text(f"MCP_LAB_STATE_ROOT={self.state_root}\n")
        # Docker is visible only on the operator's PATH. Never run a real daemon.
        (self.root / "docker").touch(mode=0o700)
        self.enterContext(patch.dict(os.environ, {
            "PATH": str(self.root), "MCP_LAB_STATE_DIR": str(self.state_root),
        }))
        self.runner = self.enterContext(patch("mcp_lab.deploy.run_bounded_process"))
        self.enterContext(patch("mcp_lab.diagnostics.build_identity", return_value={}))

    def test_isolated_host_snapshot_keeps_its_fixed_search_path(self):
        with patch("mcp_lab.diagnostics.shutil.which", return_value=None) as which:
            diagnostics.host_snapshot()
        which.assert_called_once_with("docker", path=os.defpath)

    def test_missing_cli_skips_docker_and_still_reports_diagnostics(self):
        with (
            patch.dict(os.environ, {"PATH": str(self.state_root)}),
            patch("mcp_lab.infrastructure._container_scope", return_value=False),
        ):
            for command, code in (("doctor", 0), ("status", 1)):
                with self.subTest(command=command), redirect_stdout(StringIO()) as output:
                    self.assertEqual(main(["--root", str(self.root), command]), code)
                    report = json.loads(output.getvalue())
                    view = report.get("deployment", report)
                    self.assertEqual(view["core"]["status"], "unreachable")
                    self.assertEqual(view["services"]["broker"], {"running": False, "health": "unknown"})
                    if command == "doctor":
                        self.assertFalse(report["docker_cli"])
                        self.assertNotIn("./mcp-lab start", json.dumps(report["findings"]))
        self.runner.assert_not_called()

    def test_cli_reads_one_fresh_config_per_command_without_explicit_state(self):
        with (
            patch.dict(os.environ, {"MCP_LAB_STATE_DIR": ""}),
            patch("mcp_lab.infrastructure._container_scope", return_value=False),
            patch("mcp_lab.diagnostics.host_snapshot", return_value={"docker_cli": False}),
            patch("mcp_lab.deploy.read_env", wraps=deploy.read_env) as read_env,
        ):
            for command, code in (("status", 1), ("doctor", 0)):
                with self.subTest(command=command), redirect_stdout(StringIO()) as output:
                    image = f"example/mcp-lab:{command}"
                    (self.root / ".env").write_text(f"MCP_LAB_STATE_ROOT={self.state_root}\nMCP_LAB_IMAGE={image}\n")
                    read_env.reset_mock()
                    self.assertEqual(main(["--root", str(self.root), command]), code)
                    report = json.loads(output.getvalue())
                    self.assertEqual(report.get("deployment", report)["installation"]["image"], image)
                    read_env.assert_called_once_with(self.root)

    def test_host_snapshot_reads_deployment_config_once_and_refreshes(self):
        env_file = self.root / ".env"
        with (
            patch("mcp_lab.diagnostics.host_snapshot", return_value={"docker_cli": False}),
            patch("mcp_lab.deploy.read_env", wraps=deploy.read_env) as read_env,
        ):
            for tag in ("old", "new"):
                state_root = self.root / tag
                image = f"example/mcp-lab:{tag}"
                env_file.write_text(f"MCP_LAB_STATE_ROOT='{state_root}'\nMCP_LAB_IMAGE={image}\n")
                with self.subTest(tag=tag):
                    installation = host_status_snapshot(self.root)["installation"]
                    self.assertEqual(installation["state_root"], str(state_root))
                    self.assertEqual(installation["image"], image)
                    read_env.assert_called_once_with(self.root)
                    read_env.reset_mock()

    def test_single_compose_snapshot_and_live_core_probe(self):
        self.runner.side_effect = [
            ProcessResult(0, '{"Service":"broker","State":"running","Health":"healthy"}\n'
                             '{"Service":"mcp","State":"running","Health":""}\n', ""),
            ProcessResult(0, json.dumps(core_snapshot()), ""),
        ]
        with patch("mcp_lab.deploy.container_owned_state", return_value=True):
            snapshot = host_status_snapshot(self.root)
        compose = ["docker", "compose", "--project-directory", str(self.root)]
        self.assertEqual([call.args[0] for call in self.runner.call_args_list], [
            [*compose, "ps", "--format", "json", "mcp", "broker"],
            [*compose, "exec", "-T", "mcp", "mcp-lab", "status"],
        ])
        self.assertTrue(snapshot["host"]["docker_cli"])
        self.assertEqual(snapshot["services"], {
            "mcp": {"running": True, "health": "unknown"},
            "broker": {"running": True, "health": "healthy"},
        })
        self.assertEqual(snapshot["core"]["status"], "healthy")
        self.assertEqual(snapshot["mcp_connectivity"], "connected")
        components = snapshot["developer_components"]
        self.assertEqual(components["source"], "container")
        self.assertEqual(components["profile_status"], "qualified")
        self.assertEqual(components["integrity_status"], "verified")
        self.assertEqual(components["agent_side_count"], 1)
        self.assertEqual(snapshot["installation"]["state_root_owner"], "container")

    def test_legacy_array_and_missing_or_non_runnable_core(self):
        for state, health in (("exited", "missing"), ("paused", "unknown"), ("restarting", "unknown")):
            with self.subTest(state=state):
                self.runner.reset_mock()
                rows = [
                    {"Service": "mcp", "State": state, "Health": "healthy"},
                    {"Service": "broker", "State": "running", "Health": "starting"},
                ]
                self.runner.return_value = ProcessResult(0, json.dumps(rows, indent=2), "")
                snapshot = host_status_snapshot(self.root)
                self.assertEqual(snapshot["services"]["mcp"], {"running": False, "health": health})
                self.assertEqual(snapshot["services"]["broker"], {"running": True, "health": "starting"})
                self.assertEqual(snapshot["core"]["status"], "unreachable")
                self.runner.assert_called_once()
        for empty in ("", "[]"):
            self.runner.reset_mock()
            self.runner.return_value = ProcessResult(0, empty, "")
            snapshot = host_status_snapshot(self.root)
            for service in snapshot["services"].values():
                self.assertEqual(service, {"running": False, "health": "missing"})
            self.runner.assert_called_once()

    def test_ambiguous_replicas_do_not_hide_a_broker_failure(self):
        rows = [{"Service": "mcp", "State": "running"}] * 2
        rows.append({"Service": "broker", "State": "running", "Health": "unhealthy"})
        self.runner.return_value = ProcessResult(0, json.dumps(rows), "")
        services = host_status_snapshot(self.root)["services"]
        self.runner.assert_called_once()
        self.assertEqual(services["mcp"], {"running": False, "health": "unknown"})
        self.assertEqual(services["broker"], {"running": True, "health": "unhealthy"})

    def test_failed_or_malformed_ps_is_not_evidence_of_a_stopped_service(self):
        row = '{"Service":"mcp","State":"running","Health":"healthy"}'
        for error in (
            ProcessResult(1, row, "daemon unreachable"),
            ProcessResult(0, row, "", stdout_truncated=True),
            ProcessResult(0, row + "\n{", ""),
            ProcessResult(0, "[null]", ""),
            ProcessRunnerError("timeout", kind="timeout"),
        ):
            with self.subTest(error=error):
                self.runner.reset_mock()
                self.runner.side_effect = [error]
                report = diagnostics.doctor_report(self.root)
                self.runner.assert_called_once()
                self.assertEqual(report["deployment"]["services"]["mcp"], {"running": False, "health": "unknown"})
                self.assertNotIn("./mcp-lab start", json.dumps(report["findings"]))
                self.assertNotIn("is not running", json.dumps(report["findings"]))

    def test_unreachable_core_preserves_the_snapshot_not_a_healthy_profile(self):
        for error in (
            ProcessResult(1, json.dumps(core_snapshot()), ""),
            ProcessResult(0, "not json", ""),
            ProcessRunnerError("timeout", kind="timeout"),
        ):
            with self.subTest(error=error):
                self.runner.side_effect = [ProcessResult(0, '{"Service":"mcp","State":"running"}', ""), error]
                snapshot = host_status_snapshot(self.root)
                self.assertTrue(snapshot["services"]["mcp"]["running"])
                self.assertEqual(snapshot["services"]["broker"]["health"], "missing")
                self.assertEqual(snapshot["core"]["status"], "unreachable")
                self.assertEqual(snapshot["mcp_connectivity"], "unreachable")
                self.assertEqual(snapshot["developer_components"]["profile_status"], "unknown")
                self.assertEqual(snapshot["developer_components"]["source"], "host")
                findings = diagnostics._doctor_findings(snapshot, snapshot["host"])
                core = next(f for f in findings if f["check"] == "core_reachability")
                self.assertIn("./mcp-lab logs", core["action"])
                self.assertNotIn("./mcp-lab start", core["action"])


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