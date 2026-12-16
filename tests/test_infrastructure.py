from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab._process import ProcessResult
from mcp_lab.infrastructure import _container_scope, configured_docker_contexts, docker_inventory, host_network_snapshot


class InfrastructureTests(unittest.TestCase):
    def test_container_scope_reads_one_fresh_cgroup_per_probe(self):
        with patch.object(Path, "exists", return_value=False), patch("mcp_lab.infrastructure._read") as read:
            for cgroup, expected in (("0::/\n", False), ("0::/libpod-abc\n", True), ("", False)):
                with self.subTest(cgroup=cgroup):
                    read.reset_mock()
                    read.return_value = cgroup
                    self.assertIs(_container_scope(), expected)
                    read.assert_called_once_with(Path("/proc/1/cgroup"), 16 * 1024)

    def test_container_marker_skips_cgroup_probe(self):
        with patch.object(Path, "exists", side_effect=[False, True]), patch("mcp_lab.infrastructure._read") as read:
            self.assertTrue(_container_scope())
            read.assert_not_called()

    def test_host_snapshot_labels_the_observed_namespace(self):
        with (
            patch("mcp_lab.infrastructure.host_snapshot", return_value={"os": "Linux", "logical_cpu_count": 8}),
            patch("mcp_lab.infrastructure._container_scope", return_value=True),
            patch("mcp_lab.infrastructure._cpu_quota", return_value=2),
            patch("mcp_lab.infrastructure._memory_limit", return_value=1024),
            patch("mcp_lab.infrastructure._interfaces", return_value=[{"name": "eth0", "index": 2, "state": "up"}]),
            patch("mcp_lab.infrastructure._default_routes", return_value=[]),
        ):
            snapshot = host_network_snapshot()
        self.assertEqual(snapshot["execution_scope"], "container")
        self.assertEqual(snapshot["effective_cpu_count"], 2)
        self.assertEqual(snapshot["memory_limit_bytes"], 1024)
        self.assertEqual(snapshot["network"]["interfaces"][0]["name"], "eth0")

    def test_docker_inventory_is_unavailable_without_an_explicit_context(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MCP_LAB_DOCKER_CONTEXT", None)
            with patch("mcp_lab.infrastructure.run_bounded_process") as run:
                result = docker_inventory()
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "ssh_context_not_configured")
        run.assert_not_called()

    def test_only_ssh_contexts_are_used_and_response_fields_are_restricted(self):
        endpoint = ProcessResult(0, json.dumps({"Host": "ssh://operator@test-host"}), "")
        host = ProcessResult(0, "29.10.1\tLinux\tx86_64\t4\t4096\n", "")
        rows = ProcessResult(
            0,
            f"{'a' * 64}\timage:v1\tapi\trunning\tUp 2 hours\t127.0.0.1:8080->80/tcp\n",
            "",
        )
        networks = ProcessResult(0, f"{'b' * 64}\tbridge\tbridge\tlocal\tfalse\n", "")
        with (
            patch.dict(os.environ, {"MCP_LAB_DOCKER_CONTEXTS": "test-host"}, clear=False),
            patch("mcp_lab.infrastructure.shutil.which", return_value="/usr/bin/docker"),
            patch("mcp_lab.infrastructure.run_bounded_process", side_effect=[endpoint, host, rows, networks]) as run,
        ):
            result = docker_inventory("test-host")
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["context"], "test-host")
        self.assertEqual(result["host"]["cpu_count"], 4)
        self.assertEqual(result["container_count"], 1)
        self.assertEqual(
            result["containers"][0],
            {
                "id": "a" * 12,
                "image": "image:v1",
                "name": "api",
                "state": "running",
                "status": "Up 2 hours",
                "ports": "127.0.0.1:8080->80/tcp",
            },
        )
        argv = run.call_args_list[2].args[0]
        self.assertEqual(argv[0:4], ["/usr/bin/docker", "--context", "test-host", "ps"])
        self.assertNotIn("/var/run/docker.sock", " ".join(argv))
        self.assertNotIn(".Command", argv[-1])
        self.assertNotIn(".Labels", argv[-1])
        self.assertEqual(result["network_count"], 1)
        self.assertEqual(result["networks"][0]["name"], "bridge")

    def test_local_socket_context_is_rejected_without_fallback(self):
        endpoint = ProcessResult(0, json.dumps({"Host": "unix:///var/run/docker.sock"}), "")
        with (
            patch.dict(os.environ, {"MCP_LAB_DOCKER_CONTEXTS": "default"}, clear=False),
            patch("mcp_lab.infrastructure.shutil.which", return_value="/usr/bin/docker"),
            patch("mcp_lab.infrastructure.run_bounded_process", return_value=endpoint) as run,
        ):
            result = docker_inventory()
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "ssh_context_unavailable_or_invalid")
        run.assert_called_once()

    def test_malformed_docker_rows_fail_closed(self):
        endpoint = ProcessResult(0, json.dumps({"Host": "ssh://test-host"}), "")
        host = ProcessResult(0, "29.10.1\tLinux\tx86_64\t4\t4096\n", "")
        rows = ProcessResult(0, "not-an-id\timage\tname\trunning\tUp\t\n", "")
        with (
            patch.dict(os.environ, {"MCP_LAB_DOCKER_CONTEXTS": "test-host"}, clear=False),
            patch("mcp_lab.infrastructure.shutil.which", return_value="/usr/bin/docker"),
            patch("mcp_lab.infrastructure.run_bounded_process", side_effect=[endpoint, host, rows]),
        ):
            result = docker_inventory("test-host")
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "docker_response_invalid")

    def test_inventory_rejects_contexts_that_are_not_configured(self):
        with (
            patch.dict(os.environ, {"MCP_LAB_DOCKER_CONTEXTS": "test-host,lab-nas"}, clear=False),
            patch("mcp_lab.infrastructure.run_bounded_process") as run,
        ):
            result = docker_inventory("unknown")
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "ssh_context_not_configured")
        run.assert_not_called()

    def test_multiple_configured_targets_require_explicit_selection(self):
        with patch.dict(os.environ, {"MCP_LAB_DOCKER_CONTEXTS": "test-host,lab-nas"}, clear=False):
            self.assertEqual(configured_docker_contexts(), {"status": "available", "contexts": ["test-host", "lab-nas"]})
            result = docker_inventory()
        self.assertEqual(result["reason"], "ssh_context_required")


if __name__ == "__main__":
    unittest.main()
