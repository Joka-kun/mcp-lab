from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.infrastructure_docker import DockerAdapter, DockerAdapterError
from mcp_lab.infrastructure_local import LocalProcessAdapter
from mcp_lab.infrastructure_operations import InfrastructureOperationError
from mcp_lab.infrastructure_state import register_target, set_target_permissions


class _FakeBase:
    def __init__(self, stdout: str, returncode: int = 0):
        self.stdout = stdout
        self.returncode = returncode
        self.calls: list[str] = []

    def execute(self, target, operation_id, arguments):
        self.calls.append(operation_id)
        return {"operation_id": operation_id, "returncode": self.returncode, "stdout": self.stdout}

    def reconcile(self, target, operation_id, arguments):
        return {"effect_observed": None, "operation_id": operation_id}


def _adapter(stdout: str, returncode: int = 0) -> tuple[DockerAdapter, _FakeBase]:
    base = _FakeBase(stdout, returncode)
    return DockerAdapter(lambda target: base), base


CONTAINERS_TSV = "\t".join(
    ["a" * 64, "nginx:latest", "web", "running", "Up 2 hours", "0.0.0.0:80->80/tcp"]
) + "\n" + "\t".join(["b" * 64, "redis:7", "cache", "exited", "Exited (0)", ""]) + "\n"


class DockerAdapterParsingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(Path(self.temporary.name) / "state")}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")

    def test_inventory_parses_containers(self):
        adapter, base = _adapter(CONTAINERS_TSV)
        result = adapter.execute(self.target, "docker.inventory", {})
        self.assertEqual(result["container_count"], 2)
        self.assertEqual(result["containers"][0]["name"], "web")
        self.assertEqual(result["containers"][0]["state"], "running")
        self.assertEqual(len(result["containers"][0]["id"]), 12)
        self.assertEqual(base.calls, ["docker.inventory"])

    def test_images_networks_volumes_parse(self):
        adapter, _ = _adapter("\t".join(["c" * 64, "nginx", "latest", "120MB"]) + "\n")
        images = adapter.execute(self.target, "docker.images.list", {})
        self.assertEqual(images["image_count"], 1)
        self.assertEqual(images["images"][0]["repository"], "nginx")

        adapter, _ = _adapter("\t".join(["d" * 64, "bridge", "bridge", "local", "false"]) + "\n")
        networks = adapter.execute(self.target, "docker.networks.list", {})
        self.assertEqual(networks["networks"][0]["ipv6"], False)

        adapter, _ = _adapter("\t".join(["data", "local", "local"]) + "\n")
        volumes = adapter.execute(self.target, "docker.volumes.list", {})
        self.assertEqual(volumes["volumes"][0]["name"], "data")

    def test_inspect_and_stats_parse_single_records(self):
        adapter, _ = _adapter("\t".join(["e" * 64, "nginx", "/web", "running", "3"]) + "\n")
        inspect = adapter.execute(self.target, "docker.container.inspect", {"container_id": "e" * 64})
        self.assertEqual(inspect["inspect"]["name"], "web")
        self.assertEqual(inspect["inspect"]["restart_count"], 3)

        adapter, _ = _adapter(
            "\t".join(["f" * 64, "0.50%", "10MiB/1GiB", "1.00%", "1kB/0B", "0B/0B"]) + "\n"
        )
        stats = adapter.execute(self.target, "docker.container.stats", {"container_id": "f" * 64})
        self.assertEqual(stats["stats"]["cpu_percent"], "0.50%")

    def test_logs_are_bounded(self):
        adapter, _ = _adapter("line\n" * 100)
        logs = adapter.execute(self.target, "docker.container.logs", {"container_id": "a" * 64})
        self.assertEqual(logs["logs"].count("\n"), 100)

    def test_lifecycle_operation_returns_outcome(self):
        adapter, base = _adapter("")
        result = adapter.execute(self.target, "docker.container.stop", {"container_id": "a" * 64})
        self.assertEqual(result, {"operation_id": "docker.container.stop", "ok": True})
        self.assertEqual(base.calls, ["docker.container.stop"])

    def test_control_characters_and_bad_columns_are_rejected(self):
        adapter, _ = _adapter("\t".join(["g" * 64, "ok\x07image", "web", "running", "Up", ""]) + "\n")
        with self.assertRaisesRegex(DockerAdapterError, "control character"):
            adapter.execute(self.target, "docker.inventory", {})

        adapter, _ = _adapter("only\tthree\tcolumns\n")
        with self.assertRaisesRegex(DockerAdapterError, "column count"):
            adapter.execute(self.target, "docker.inventory", {})

    def test_container_cap_is_enforced(self):
        rows = "\n".join(
            "\t".join([f"{i:064x}", "img", f"c{i}", "running", "Up", ""]) for i in range(600)
        )
        adapter, _ = _adapter(rows + "\n")
        result = adapter.execute(self.target, "docker.inventory", {})
        self.assertEqual(result["container_count"], 512)

    def test_empty_inventory_is_valid(self):
        adapter, _ = _adapter("")
        result = adapter.execute(self.target, "docker.inventory", {})
        self.assertEqual(result["container_count"], 0)
        self.assertEqual(result["containers"], [])

    def test_reconcile_reports_unknown_effect(self):
        adapter, _ = _adapter("")
        observation = adapter.reconcile(self.target, "docker.inventory", {})
        self.assertIsNone(observation["effect_observed"])

    def test_missing_base_fails_closed(self):
        adapter = DockerAdapter(lambda target: None)
        with self.assertRaises(InfrastructureOperationError):
            adapter.execute(self.target, "docker.inventory", {})


@unittest.skipUnless(shutil.which("docker"), "docker CLI is not available")
class DockerAdapterIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")
        set_target_permissions(
            self.target.id,
            ["docker.inventory", "docker.images.list", "docker.networks.list", "docker.volumes.list"],
        )
        self.adapter = DockerAdapter(
            lambda target: LocalProcessAdapter(
                "docker", executable=shutil.which("docker"), cwd=Path(tempfile.gettempdir())
            )
        )

    def test_real_docker_inventory_is_bounded_and_typed(self):
        result = self.adapter.execute(self.target, "docker.inventory", {})
        self.assertIn("containers", result)
        self.assertIsInstance(result["container_count"], int)
        for container in result["containers"]:
            self.assertEqual(len(container["id"]), 12)
            self.assertNotIn("\t", container["name"])

    def test_real_docker_images_networks_volumes(self):
        for operation, key in (
            ("docker.images.list", "images"),
            ("docker.networks.list", "networks"),
            ("docker.volumes.list", "volumes"),
        ):
            result = self.adapter.execute(self.target, operation, {})
            self.assertIn(key, result)
            self.assertIsInstance(result[key], list)


if __name__ == "__main__":
    unittest.main()