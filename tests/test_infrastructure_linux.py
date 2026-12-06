from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab._process import ProcessResult
from mcp_lab.infrastructure_linux import LinuxAdapter, LinuxOperationError
from mcp_lab.infrastructure_state import register_target, set_target_permissions

_LINUX_OPERATIONS = [
    "linux.host",
    "linux.processes",
    "linux.services",
    "linux.journal",
    "linux.filesystem",
]


class _FakeRunner:
    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = ""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr
        self.calls: list[list[str]] = []

    def __call__(self, argv, *, cwd, environment, timeout_seconds, max_total_output_bytes):
        self.calls.append(list(argv))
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
            "Filesystem 1K-blocks Used Available Use% Mounted on\n"
            "overlay 100000 50000 50000 50% /\n"
            "tmpfs 65536 0 65536 0% /dev\n"
        )
        adapter = LinuxAdapter(runner=_FakeRunner(stdout=stdout))
        result = adapter.execute(self.target, "linux.filesystem", {})
        self.assertEqual(result["filesystem_count"], 2)
        self.assertEqual(result["filesystems"][0]["mount"], "/")

    def test_host_reports_bounded_uname(self):
        adapter = LinuxAdapter(runner=_FakeRunner(stdout="Linux host 6.1.0 #1 SMP\n"))
        result = adapter.execute(self.target, "linux.host", {})
        self.assertIn("Linux host", result["host"]["uname"])

    def test_journal_pagination(self):
        stdout = "\n".join(f"Jan 01 00:00:{i:02d} host svc[{i}]: line" for i in range(20))
        adapter = LinuxAdapter(runner=_FakeRunner(stdout=stdout))
        result = adapter.execute(self.target, "linux.journal", {"limit": 5})
        self.assertEqual(result["entry_count"], 5)
        self.assertEqual(len(result["journal"]), 5)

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


if __name__ == "__main__":
    unittest.main()