from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab._process import ProcessResult, run_bounded_process
from mcp_lab.infrastructure_linux import LinuxAdapter, LinuxOperationError
from mcp_lab.infrastructure_operations import (
    InfrastructureOperationError,
    normalize_operation,
    operation_definition,
)
from mcp_lab.infrastructure_state import register_target, set_target_permissions

_LINUX_OPERATIONS = [
    "linux.host",
    "linux.modules",
    "linux.processes",
    "linux.services",
    "linux.journal",
    "linux.filesystem",
    "linux.service.status",
    "linux.service.start",
    "linux.service.stop",
    "linux.service.restart",
    "linux.service.enable",
    "linux.service.disable",
]

class _FakeRunner:
    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = ""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []

    def __call__(self, argv, *, cwd, environment, timeout_seconds, max_total_output_bytes):
        self.calls.append(list(argv))
        self.kwargs.append(
            {"timeout_seconds": timeout_seconds, "max_total_output_bytes": max_total_output_bytes}
        )
        return ProcessResult(returncode=self.returncode, stdout=self.stdout, stderr=self.stderr)


class LinuxAdapterUnitTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(Path(self.temporary.name) / "state")}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("lx", "linux", "local")
        set_target_permissions(self.target.id, _LINUX_OPERATIONS)

    def test_processes_parse_and_honour_pagination(self):
        stdout = "\n".join(f" {i} 0 root 0.0 0.0 00:0{i} proc{i}" for i in range(10))
        adapter = LinuxAdapter(runner=_FakeRunner(stdout=stdout))
        result = adapter.execute(self.target, "linux.processes", {"limit": 3})
        self.assertEqual(result["process_count"], 3)
        self.assertEqual(result["processes"][0]["command"], "proc0")
        self.assertEqual(result["processes"][0]["user"], "root")

    def test_filesystem_parse_skips_header(self):
        stdout = (
            "Filesystem Type Size Used Avail Use% Mounted on\n"
            "overlay overlay 100G 50G 50G 50% /\n"
            "tmpfs tmpfs 64M 0 64M 0% /with space\n"
        )
        adapter = LinuxAdapter(runner=_FakeRunner(stdout=stdout))
        result = adapter.execute(self.target, "linux.filesystem", {})
        self.assertEqual(result["filesystem_count"], 2)
        self.assertEqual(result["filesystems"][0], {
            "device": "overlay", "size": "100G", "used": "50G",
            "available": "50G", "use_percent": "50%", "mount": "/",
        })
        self.assertEqual(result["filesystems"][1], {
            "device": "tmpfs", "size": "64M", "used": "0",
            "available": "64M", "use_percent": "0%", "mount": "/with space",
        })

    def test_host_reports_bounded_uname(self):
        adapter = LinuxAdapter(runner=_FakeRunner(stdout="Linux host 6.1.0 #1 SMP\n"))
        result = adapter.execute(self.target, "linux.host", {})
        self.assertIn("Linux host", result["host"]["uname"])

    def test_module_inventory_uses_fixed_argv_and_excludes_addresses(self):
        runner = _FakeRunner(stdout="snd_hda_intel 65536 2 - Live 0x01234\n")
        adapter = LinuxAdapter(runner=runner)
        result = adapter.execute(self.target, "linux.modules", {})
        self.assertEqual(runner.calls, [["cat", "/proc/modules"]])
        self.assertEqual(result["modules"], [{"name": "snd_hda_intel", "size_bytes": 65536, "references": 2}])
        with self.assertRaises(InfrastructureOperationError):
            adapter.execute(self.target, "linux.modules", {"path": "/proc/kallsyms"})

    def test_journal_pagination(self):
        stdout = "\n".join(f"Jan 01 00:00:{i:02d} host svc[{i}]: line" for i in range(20))
        adapter = LinuxAdapter(runner=_FakeRunner(stdout=stdout))
        with patch("mcp_lab.infrastructure_linux.bounded_field", side_effect=lambda value, size: value[:size]) as bound:
            result = adapter.execute(self.target, "linux.journal", {"limit": 5})
        self.assertEqual(result["entry_count"], 5)
        self.assertEqual(result["journal"], stdout.splitlines()[:5])
        self.assertEqual(bound.call_count, 5)

    def test_services_parse(self):
        stdout = (
            "  UNIT LOAD ACTIVE SUB DESCRIPTION\n"
            "  nginx.service loaded active running A high performance web server\n"
        )
        adapter = LinuxAdapter(runner=_FakeRunner(stdout=stdout))
        result = adapter.execute(self.target, "linux.services", {"limit": 10})
        self.assertEqual(result["service_count"], 1)
        self.assertEqual(result["services"][0]["unit"], "nginx.service")
        self.assertEqual(result["services"][0]["active"], "active")

    def test_nonzero_exit_raises(self):
        adapter = LinuxAdapter(runner=_FakeRunner(returncode=1, stderr="boom"))
        with self.assertRaisesRegex(LinuxOperationError, "boom"):
            adapter.execute(self.target, "linux.host", {})

    def test_remote_target_uses_ssh_transport(self):
        remote = register_target(
            "lxr", "linux", "ssh://operator@host", host_key_sha256="a" * 64, credential_ref="k"
        )
        set_target_permissions(remote.id, _LINUX_OPERATIONS)

        class _StubRemote:
            def __init__(self, provider, *, credentials_dir=None):
                self.provider = provider

            def execute(self, target, operation_id, arguments):
                return {"operation_id": operation_id, "returncode": 0, "stdout": "Linux remote 6.1.0\n"}

        with patch("mcp_lab.infrastructure_ssh.RemoteProcessAdapter", _StubRemote):
            adapter = LinuxAdapter()
            result = adapter.execute(remote, "linux.host", {})
        self.assertIn("Linux remote", result["host"]["uname"])

    def test_reconcile_reports_unknown_effect(self):
        adapter = LinuxAdapter(runner=_FakeRunner())
        observation = adapter.reconcile(self.target, "linux.host", {})
        self.assertIsNone(observation["effect_observed"])

    def test_service_change_operations_use_fixed_allowlisted_argv(self):
        for action in ("start", "stop", "restart", "enable", "disable"):
            runner = _FakeRunner()
            adapter = LinuxAdapter(runner=runner)
            result = adapter.execute(self.target, f"linux.service.{action}", {"unit": "demo.service"})
            self.assertEqual(runner.calls[0], ["systemctl", action, "demo.service"])
            self.assertTrue(result["ok"])
            self.assertEqual(result["unit"], "demo.service")
        runner = _FakeRunner(stdout="ActiveState=active\nSubState=running\nUnitFileState=enabled\n")
        adapter = LinuxAdapter(runner=runner)
        result = adapter.execute(self.target, "linux.service.status", {"unit": "demo.service"})
        self.assertEqual(
            runner.calls[0],
            ["systemctl", "show", "demo.service", "--property=ActiveState",
             "--property=SubState", "--property=UnitFileState", "--no-pager"],
        )
        self.assertEqual(result["active_state"], "active")
        self.assertEqual(result["sub_state"], "running")
        self.assertEqual(result["unit_file_state"], "enabled")
        self.assertEqual(result["unit"], "demo.service")

    def test_service_change_risk_classes(self):
        for action in ("start", "stop", "restart", "enable", "disable"):
            self.assertEqual(operation_definition(f"linux.service.{action}").risk, "change")
        self.assertEqual(operation_definition("linux.service.status").risk, "read-only")

    def test_service_unit_allowlist_rejects_injection(self):
        for bad in (
            "demo",
            "demo.service; rm -rf /",
            "../etc/passwd",
            "a b.service",
            "demo.service\nstop",
            "",
        ):
            with self.assertRaises(InfrastructureOperationError):
                normalize_operation("linux.service.stop", "linux", {"unit": bad})
        _definition, normalized, scope = normalize_operation(
            "linux.service.stop", "linux", {"unit": "demo.service"}
        )
        self.assertEqual(scope, "linux/service/demo.service")
        self.assertEqual(normalized["unit"], "demo.service")

    def test_service_reconcile_observes_expected_state(self):
        cases = [
            ("linux.service.stop", "ActiveState=active\nSubState=running\n", False),
            ("linux.service.stop", "ActiveState=inactive\nSubState=dead\n", True),
            ("linux.service.start", "ActiveState=inactive\nSubState=dead\n", False),
            ("linux.service.start", "ActiveState=active\nSubState=running\n", True),
            ("linux.service.restart", "ActiveState=activating\n", False),
            ("linux.service.restart", "ActiveState=active\nSubState=running\n", None),
            ("linux.service.enable", "UnitFileState=enabled\n", True),
            ("linux.service.enable", "UnitFileState=disabled\n", False),
            ("linux.service.disable", "UnitFileState=disabled\n", True),
            ("linux.service.disable", "UnitFileState=disabled-runtime\n", True),
        ]
        for operation_id, stdout, expected in cases:
            adapter = LinuxAdapter(runner=_FakeRunner(stdout=stdout))
            observation = adapter.reconcile(self.target, operation_id, {"unit": "demo.service"})
            self.assertEqual(observation["effect_observed"], expected, operation_id)
            self.assertEqual(observation["unit"], "demo.service")

    def test_service_reconcile_rejects_invalid_unit(self):
        adapter = LinuxAdapter(runner=_FakeRunner())
        with self.assertRaises(LinuxOperationError):
            adapter.reconcile(self.target, "linux.service.stop", {"unit": "not a unit"})
        with self.assertRaises(LinuxOperationError):
            adapter.reconcile(self.target, "linux.service.stop", {})

    def test_service_prefix_is_prepended_to_local_argv(self):
        runner = _FakeRunner()
        adapter = LinuxAdapter(runner=runner, service_prefix=("sudo", "-n"))
        adapter.execute(self.target, "linux.service.stop", {"unit": "demo.service"})
        self.assertEqual(runner.calls[0], ["sudo", "-n", "systemctl", "stop", "demo.service"])

    def test_catalog_deadlines_and_output_budgets_reach_the_runner(self):
        for operation_id, arguments in (
            ("linux.host", {}),
            ("linux.processes", {"limit": 5}),
            ("linux.service.status", {"unit": "demo.service"}),
        ):
            runner = _FakeRunner(stdout="")
            adapter = LinuxAdapter(runner=runner)
            adapter.execute(self.target, operation_id, arguments)
            definition = operation_definition(operation_id)
            self.assertEqual(
                runner.kwargs[0]["timeout_seconds"], definition.timeout_seconds, operation_id
            )
            self.assertEqual(
                runner.kwargs[0]["max_total_output_bytes"],
                definition.max_output_bytes,
                operation_id,
            )


@unittest.skipUnless(shutil.which("uname") and shutil.which("ps"), "linux tools unavailable")
class LinuxAdapterIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(Path(self.temporary.name) / "state")}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("lx", "linux", "local")
        set_target_permissions(self.target.id, _LINUX_OPERATIONS)
        self.adapter = LinuxAdapter()

    def test_real_host_processes_and_filesystem(self):
        host = self.adapter.execute(self.target, "linux.host", {})
        self.assertTrue(host["host"]["uname"])

        processes = self.adapter.execute(self.target, "linux.processes", {"limit": 5})
        self.assertLessEqual(processes["process_count"], 5)
        self.assertGreaterEqual(processes["process_count"], 1)
        for process in processes["processes"]:
            self.assertTrue(process["pid"])

        filesystem = self.adapter.execute(self.target, "linux.filesystem", {})
        self.assertGreaterEqual(filesystem["filesystem_count"], 1)
        for entry in filesystem["filesystems"]:
            self.assertTrue(entry["mount"])


def _sudo_broker_available() -> bool:
    if not shutil.which("systemctl") or not shutil.which("sudo"):
        return False
    try:
        result = run_bounded_process(
            ["sudo", "-n", "true"],
            cwd=Path("/tmp"),
            environment={"PATH": "/usr/bin:/bin:/usr/local/bin:/sbin:/usr/sbin", "LC_ALL": "C.UTF-8"},
            timeout_seconds=10,
            max_total_output_bytes=1024,
        )
    except Exception:
        return False
    return result.returncode == 0


_DISPOSABLE_UNIT_CONTENT = (
    "[Unit]\nDescription=MCP Lab disposable service test\n\n"
    "[Service]\nType=exec\nExecStart=/bin/sleep 300\n\n"
    "[Install]\nWantedBy=multi-user.target\n"
)


@unittest.skipUnless(
    _sudo_broker_available(), "systemctl behind a non-interactive sudo broker is unavailable"
)
class DisposableHostServiceChangeTests(unittest.TestCase):
    """Exercise allowlisted service changes and recovery on a real host."""

    UNIT = "mcp-lab-disposable.service"
    UNIT_PATH = "/etc/systemd/system/mcp-lab-disposable.service"

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(Path(self.temporary.name) / "state")}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("lx-disposable", "linux", "local")
        set_target_permissions(self.target.id, _LINUX_OPERATIONS)
        self.adapter = LinuxAdapter(service_prefix=("sudo", "-n"))
        self._sudo(["tee", self.UNIT_PATH], input=_DISPOSABLE_UNIT_CONTENT.encode("utf-8"))
        self._sudo(["systemctl", "daemon-reload"])
        self.addCleanup(self._cleanup)

    def _sudo(self, argv: list[str], input: bytes | None = None):
        result = run_bounded_process(
            ["sudo", "-n", *argv],
            cwd=Path("/tmp"),
            environment={"PATH": "/usr/bin:/bin:/usr/local/bin:/sbin:/usr/sbin", "LC_ALL": "C.UTF-8"},
            timeout_seconds=30,
            max_total_output_bytes=16 * 1024,
            input=input,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def _cleanup(self):
        for argv in (
            ["systemctl", "disable", "--now", self.UNIT],
            ["rm", "-f", self.UNIT_PATH],
        ):
            try:
                self._sudo(argv)
            except Exception:
                pass
        try:
            self._sudo(["systemctl", "daemon-reload"])
        except Exception:
            pass

    def _status(self) -> dict:
        return self.adapter.execute(self.target, "linux.service.status", {"unit": self.UNIT})

    def test_lifecycle_changes_and_interruption_recovery(self):
        self.assertEqual(self._status()["active_state"], "inactive")
        self.adapter.execute(self.target, "linux.service.start", {"unit": self.UNIT})
        self.assertEqual(self._status()["active_state"], "active")
        self.adapter.execute(self.target, "linux.service.restart", {"unit": self.UNIT})
        self.assertEqual(self._status()["active_state"], "active")
        self.adapter.execute(self.target, "linux.service.stop", {"unit": self.UNIT})
        self.assertEqual(self._status()["active_state"], "inactive")
        self.adapter.execute(self.target, "linux.service.enable", {"unit": self.UNIT})
        self.assertEqual(self._status()["unit_file_state"], "enabled")
        self.adapter.execute(self.target, "linux.service.disable", {"unit": self.UNIT})
        self.assertIn(self._status()["unit_file_state"], {"disabled", "disabled-runtime"})

        # An interrupted run is reconciled against the real unit state, never
        # replayed blindly: the completed stop is observed, the stale start is not.
        stop_observation = self.adapter.reconcile(
            self.target, "linux.service.stop", {"unit": self.UNIT}
        )
        self.assertTrue(stop_observation["effect_observed"])
        start_observation = self.adapter.reconcile(
            self.target, "linux.service.start", {"unit": self.UNIT}
        )
        self.assertFalse(start_observation["effect_observed"])


if __name__ == "__main__":
    unittest.main()
