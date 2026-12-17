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
from mcp_lab.infrastructure_state import (
    InfrastructureTargetError,
    register_target,
    set_target_permissions,
)
from tests.docker_probe import docker_daemon_available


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

    def test_logs_preserve_the_exact_utf8_byte_budget(self):
        limit = 64 * 1024
        for original, expected in (
            ("x" * limit, "x" * limit),
            ("x" * (limit + 1), "x" * limit),
            ("é" * (limit // 2), "é" * (limit // 2)),
            ("x" * (limit - 1) + "€", "x" * (limit - 1)),
            ("x" * (limit - 2) + "😀", "x" * (limit - 2)),
        ):
            with self.subTest(expected_bytes=len(expected.encode("utf-8"))):
                adapter, _ = _adapter(original)
                logs = adapter.execute(self.target, "docker.container.logs", {"container_id": "a" * 64})
                self.assertEqual(logs["logs"], expected)
                self.assertLessEqual(len(logs["logs"].encode("utf-8")), limit)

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


@unittest.skipUnless(docker_daemon_available(), "docker CLI or daemon is not available")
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


class _ScriptedBase:
    """A base executor that returns canned stdout per operation."""

    def __init__(self, responses: dict[str, str] | None = None):
        self.responses = responses or {}
        self.calls: list[str] = []

    def execute(self, target, operation_id, arguments):
        self.calls.append(operation_id)
        return {"operation_id": operation_id, "returncode": 0, "stdout": self.responses.get(operation_id, "")}

    def reconcile(self, target, operation_id, arguments):
        return {"effect_observed": None, "operation_id": operation_id}


INSPECT_TSV = "\t".join(["a" * 64, "nginx:latest", "/web", "running", "0"]) + "\n"
IMAGES_TSV = "\t".join(["b" * 64, "nginx", "latest", "120MB"]) + "\n"
NETWORKS_TSV = "\t".join(["c" * 64, "mynet", "bridge", "local", "false"]) + "\n"
VOLUMES_TSV = "\t".join(["data", "local", "local"]) + "\n"


class DockerAdapterPreviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(Path(self.temporary.name) / "state")}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")

    def _adapter(self, responses):
        base = _ScriptedBase(responses)
        return DockerAdapter(lambda target: base), base

    def test_container_remove_preview_inspects_the_container(self):
        adapter, base = self._adapter({"docker.container.inspect": INSPECT_TSV})
        preview = adapter.preview(self.target, "docker.container.remove", {"container_id": "a" * 64})
        self.assertEqual(preview["resource"], "container")
        self.assertTrue(preview["present"])
        self.assertEqual(preview["affected"]["name"], "web")
        self.assertEqual(base.calls, ["docker.container.inspect"])

    def test_image_remove_preview_matches_the_reference(self):
        adapter, _ = self._adapter({"docker.images.list": IMAGES_TSV})
        preview = adapter.preview(self.target, "docker.image.remove", {"image": "nginx:latest"})
        self.assertEqual(preview["resource"], "image")
        self.assertTrue(preview["present"])
        self.assertEqual(preview["affected"]["repository"], "nginx")

    def test_network_and_volume_remove_preview_match_by_name(self):
        adapter, _ = self._adapter({"docker.networks.list": NETWORKS_TSV, "docker.volumes.list": VOLUMES_TSV})
        network = adapter.preview(self.target, "docker.network.remove", {"network": "mynet"})
        self.assertTrue(network["present"])
        volume = adapter.preview(self.target, "docker.volume.remove", {"volume": "data"})
        self.assertTrue(volume["present"])

    def test_missing_resource_reports_absent(self):
        adapter, _ = self._adapter({"docker.volumes.list": VOLUMES_TSV})
        preview = adapter.preview(self.target, "docker.volume.remove", {"volume": "ghost"})
        self.assertFalse(preview["present"])
        self.assertIsNone(preview["affected"])

    def test_non_removal_operation_has_no_preview(self):
        adapter, _ = self._adapter({})
        preview = adapter.preview(self.target, "docker.container.stop", {"container_id": "a" * 64})
        self.assertFalse(preview["present"])
        self.assertIsNone(preview["resource"])


class DockerControlPlaneTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")
        self.target = set_target_permissions(
            self.target.id, ["docker.inventory", "docker.container.remove", "docker.volume.remove"]
        )
        import mcp_lab.infrastructure_control as control

        self._previous = control._ADAPTERS.get("docker")
        self.base = _ScriptedBase({"docker.container.inspect": INSPECT_TSV})
        control._ADAPTERS["docker"] = DockerAdapter(lambda target: self.base)

        def restore():
            if self._previous is None:
                control._ADAPTERS.pop("docker", None)
            else:
                control._ADAPTERS["docker"] = self._previous

        self.addCleanup(restore)

    def test_ungranted_destructive_operation_is_denied(self):
        from mcp_lab.infrastructure_control import prepare_operation

        narrow = register_target("narrow", "docker", "local", privilege_level="rootless")
        set_target_permissions(narrow.id, ["docker.inventory"])
        with self.assertRaisesRegex(InfrastructureOperationError, "not granted"):
            prepare_operation(narrow.id, "docker.container.remove", {"container_id": "a" * 64}, "deny-req-0001")

    def test_destructive_remove_requires_confirmation_then_executes(self):
        from mcp_lab.infrastructure_control import (
            confirm_operation_plan,
            execute_operation_plan,
            prepare_operation,
        )

        plan = prepare_operation(
            self.target.id, "docker.container.remove", {"container_id": "a" * 64}, "rm-req-0001"
        )
        self.assertEqual(plan.status, "planned")
        confirmed = confirm_operation_plan(plan.id, plan.confirmation_token)
        self.assertEqual(confirmed.status, "confirmed")
        result = execute_operation_plan(plan.id)
        self.assertEqual(result.status, "completed")

    def test_critical_volume_remove_requires_recovery_then_executes(self):
        from mcp_lab.infrastructure_control import (
            confirm_operation_plan,
            execute_operation_plan,
            prepare_operation,
            record_plan_recovery,
        )

        plan = prepare_operation(self.target.id, "docker.volume.remove", {"volume": "data"}, "vol-req-0001")
        confirm_operation_plan(plan.id, plan.confirmation_token)
        with self.assertRaisesRegex(InfrastructureOperationError, "recovery"):
            execute_operation_plan(plan.id)
        record_plan_recovery(plan.id, {"strategy": "restore-from-backup", "steps": ["pg_dump"]})
        result = execute_operation_plan(plan.id)
        self.assertEqual(result.status, "completed")


@unittest.skipUnless(docker_daemon_available(), "docker CLI or daemon is not available")
class DockerLifecycleIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.docker = shutil.which("docker")
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")
        set_target_permissions(
            self.target.id,
            [
                "docker.inventory",
                "docker.container.start",
                "docker.container.stop",
                "docker.container.restart",
                "docker.container.pause",
                "docker.container.unpause",
                "docker.container.remove",
            ],
        )
        self.adapter = DockerAdapter(
            lambda target: LocalProcessAdapter("docker", executable=self.docker, cwd=Path(tempfile.gettempdir()))
        )
        self.container_id: str | None = None

    def tearDown(self):
        if self.container_id is not None:
            import subprocess

            subprocess.run(
                [self.docker, "rm", "-f", self.container_id],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )

    def _create_container(self) -> str:
        import subprocess

        listing = subprocess.run(
            [self.docker, "images", "--format", "{{.Repository}}:{{.Tag}}"],
            stdout=subprocess.PIPE,
            text=True,
            check=False,
        )
        candidates = [
            line.strip()
            for line in listing.stdout.splitlines()
            if line.strip() and not line.endswith(":<none>")
        ]
        if not candidates:
            self.skipTest("no local Docker image available for a disposable container")
        image = candidates[0]
        created = subprocess.run(
            [self.docker, "create", "--entrypoint", "sleep", image, "300"],
            stdout=subprocess.PIPE,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            self.skipTest(f"could not create a disposable container from {image}")
        return created.stdout.strip()

    def test_lifecycle_and_preview_against_real_docker(self):
        self.container_id = self._create_container()
        cid = self.container_id
        for operation in (
            "docker.container.start",
            "docker.container.pause",
            "docker.container.unpause",
            "docker.container.restart",
            "docker.container.stop",
        ):
            result = self.adapter.execute(self.target, operation, {"container_id": cid})
            self.assertTrue(result["ok"], f"{operation} did not succeed")
        preview = self.adapter.preview(self.target, "docker.container.remove", {"container_id": cid})
        self.assertEqual(preview["resource"], "container")
        removed = self.adapter.execute(self.target, "docker.container.remove", {"container_id": cid})
        self.assertTrue(removed["ok"])
        self.container_id = None


_LITERAL_TAB = chr(92) + "t"
PRIVILEGE_ROOTFUL_TSV = _LITERAL_TAB.join(
    ["29.10.1", "CachyOS", "x86_64", "/var/lib/docker", "systemd", "2", '["name=seccomp,profile=builtin"]']
)
PRIVILEGE_ROOTLESS_TSV = _LITERAL_TAB.join(
    ["29.10.1", "Ubuntu", "x86_64", "/home/op/.local/share/docker", "fuse-overlayfs", "2", '["name=rootless"]']
)


class DockerPrivilegeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(Path(self.temporary.name) / "state")}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_privilege_reports_rootful_daemon(self):
        base = _ScriptedBase({"docker.privilege": PRIVILEGE_ROOTFUL_TSV})
        adapter = DockerAdapter(lambda target: base)
        target = register_target("rootful", "docker", "local", privilege_level="host-admin-equivalent")
        privilege = adapter.execute(target, "docker.privilege", {})["privilege"]
        self.assertEqual(privilege["server_version"], "29.10.1")
        self.assertEqual(privilege["docker_root_dir"], "/var/lib/docker")
        self.assertFalse(privilege["rootless"])

    def test_privilege_reports_rootless_daemon(self):
        base = _ScriptedBase({"docker.privilege": PRIVILEGE_ROOTLESS_TSV})
        adapter = DockerAdapter(lambda target: base)
        target = register_target("rootless", "docker", "local", privilege_level="rootless")
        privilege = adapter.execute(target, "docker.privilege", {})["privilege"]
        self.assertTrue(privilege["rootless"])
        self.assertEqual(privilege["docker_root_dir"], "/home/op/.local/share/docker")

    def test_custom_data_root_is_not_evidence_of_rootless(self):
        stdout = PRIVILEGE_ROOTFUL_TSV.replace("/var/lib/docker", "/srv/docker")
        adapter = DockerAdapter(lambda target: _ScriptedBase({"docker.privilege": stdout}))
        target = register_target("custom-root", "docker", "local")
        self.assertFalse(adapter.execute(target, "docker.privilege", {})["privilege"]["rootless"])

    def test_invalid_security_options_are_rejected(self):
        stdout = PRIVILEGE_ROOTFUL_TSV.rsplit(_LITERAL_TAB, 1)[0] + _LITERAL_TAB + "{}"
        adapter = DockerAdapter(lambda target: _ScriptedBase({"docker.privilege": stdout}))
        target = register_target("invalid-info", "docker", "local")
        with self.assertRaisesRegex(DockerAdapterError, "security options"):
            adapter.execute(target, "docker.privilege", {})

    def test_rootful_change_grant_requires_explicit_acceptance(self):
        with self.assertRaisesRegex(InfrastructureTargetError, "privilege acceptance"):
            register_target(
                "rootful-noaccept", "docker", "local",
                privilege_level="host-admin-equivalent", rootful_accepted=False,
                allowed_operations=["docker.container.stop"],
            )
        accepted = register_target(
            "rootful-accepted", "docker", "local",
            privilege_level="host-admin-equivalent", rootful_accepted=True,
            allowed_operations=["docker.container.stop"],
        )
        self.assertTrue(accepted.rootful_accepted)

    def test_readonly_privilege_runs_on_unaccepted_rootful_target(self):
        import mcp_lab.infrastructure_control as control
        from mcp_lab.infrastructure_control import (
            evaluate_operation,
            execute_operation_plan,
            prepare_operation,
        )

        target = register_target(
            "rootful-readonly", "docker", "local",
            privilege_level="host-admin-equivalent", rootful_accepted=False,
            allowed_operations=["docker.privilege"],
        )
        previous = control._ADAPTERS.get("docker")
        control._ADAPTERS["docker"] = DockerAdapter(
            lambda t: _ScriptedBase({"docker.privilege": PRIVILEGE_ROOTFUL_TSV})
        )

        def restore():
            if previous is None:
                control._ADAPTERS.pop("docker", None)
            else:
                control._ADAPTERS["docker"] = previous

        self.addCleanup(restore)
        self.assertTrue(evaluate_operation(target.id, "docker.privilege", {}).allowed)
        plan = prepare_operation(target.id, "docker.privilege", {}, "priv-req-0001")
        self.assertEqual(plan.status, "confirmed")
        self.assertEqual(execute_operation_plan(plan.id).status, "completed")


@unittest.skipUnless(docker_daemon_available(), "docker CLI or daemon is not available")
class DockerPrivilegeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")
        set_target_permissions(self.target.id, ["docker.privilege"])
        self.adapter = DockerAdapter(
            lambda target: LocalProcessAdapter(
                "docker", executable=shutil.which("docker"), cwd=Path(tempfile.gettempdir())
            )
        )

    def test_real_docker_privilege_reports_bounded_facts(self):
        privilege = self.adapter.execute(self.target, "docker.privilege", {})["privilege"]
        self.assertIsInstance(privilege["rootless"], bool)
        self.assertIsInstance(privilege["server_version"], str)
        self.assertNotIn(chr(9), privilege["docker_root_dir"])

if __name__ == "__main__":
    unittest.main()