from __future__ import annotations

import unittest
from unittest.mock import patch

from mcp_lab.infrastructure_operations import (
    InfrastructureOperationError,
    normalize_operation,
    operation_catalog,
    operation_definition,
)


class InfrastructureOperationCatalogueTests(unittest.TestCase):
    def test_catalogue_has_unique_typed_docker_operations_and_risk_classes(self):
        operations = operation_catalog("docker")
        identifiers = [operation.id for operation in operations]
        self.assertEqual(len(identifiers), len(set(identifiers)))
        self.assertIn("docker.inventory", identifiers)
        self.assertIn("docker.container.remove", identifiers)
        self.assertIn("docker.volume.remove", identifiers)
        self.assertEqual(operation_definition("docker.inventory").risk, "read-only")
        self.assertEqual(operation_definition("docker.container.stop").risk, "change")
        self.assertEqual(operation_definition("docker.container.remove").risk, "destructive")
        self.assertEqual(operation_definition("docker.volume.remove").risk, "critical")

    def test_inventory_builder_uses_fixed_read_only_argv(self):
        definition, arguments, resource_key = normalize_operation("docker.inventory", "docker")
        self.assertEqual(arguments, {})
        self.assertEqual(resource_key, "docker/*")
        self.assertEqual(
            definition.build_argv(arguments),
            ["ps", "--all", "--no-trunc", "--format", "{{.ID}}\\t{{.Image}}\\t{{.Names}}\\t{{.State}}\\t{{.Status}}\\t{{.Ports}}"],
        )

    def test_typed_container_action_builds_structured_arguments_and_resource_scope(self):
        container_id = "a" * 64
        definition, arguments, resource_key = normalize_operation(
            "docker.container.stop", "docker", {"container_id": container_id}
        )
        self.assertEqual(resource_key, f"container/{container_id}")
        self.assertEqual(definition.build_argv(arguments), ["stop", container_id])
        self.assertFalse(definition.cancellation_supported)

    def test_logs_bound_tail_and_default(self):
        definition, arguments, _ = normalize_operation(
            "docker.container.logs", "docker", {"container_id": "b" * 64}
        )
        self.assertEqual(arguments["tail"], 100)
        self.assertEqual(definition.build_argv(arguments), ["logs", "--timestamps", "--tail", "100", "b" * 64])

    def test_rejects_shell_injection_unknown_args_invalid_ids_and_risk_bypass(self):
        with self.assertRaisesRegex(InfrastructureOperationError, "hexadecimal"):
            normalize_operation("docker.container.stop", "docker", {"container_id": "id; rm -rf /"})
        with self.assertRaisesRegex(InfrastructureOperationError, "undeclared"):
            normalize_operation("docker.inventory", "docker", {"command": "docker rm x"})
        with self.assertRaisesRegex(InfrastructureOperationError, "tail"):
            normalize_operation("docker.container.logs", "docker", {"container_id": "c" * 12, "tail": True})
        with self.assertRaisesRegex(InfrastructureOperationError, "provider"):
            normalize_operation("docker.inventory", "linux", {})
        with self.assertRaisesRegex(InfrastructureOperationError, "not registered"):
            normalize_operation("docker.container.exec", "docker", {"container_id": "c" * 12})

    def test_image_references_are_validated_without_shell_interpolation(self):
        definition, arguments, resource_key = normalize_operation(
            "docker.image.pull", "docker", {"image": "ghcr.io/example/app:1.2.3"}
        )
        self.assertEqual(definition.build_argv(arguments), ["pull", "ghcr.io/example/app:1.2.3"])
        self.assertEqual(resource_key, "image/ghcr.io/example/app:1.2.3")
        with self.assertRaisesRegex(InfrastructureOperationError, "image"):
            normalize_operation("docker.image.pull", "docker", {"image": "app:latest;whoami"})

    def test_operation_limits_are_finite(self):
        for operation in operation_catalog():
            with self.subTest(operation=operation.id):
                self.assertGreater(operation.timeout_seconds, 0)
                self.assertLessEqual(operation.timeout_seconds, 300)
                self.assertGreater(operation.max_output_bytes, 0)
                self.assertLessEqual(operation.max_output_bytes, 512 * 1024)

    def test_invalid_operation_input_never_starts_a_process(self):
        with patch("subprocess.Popen") as popen, patch("mcp_lab._process.run_bounded_process") as runner:
            with self.assertRaises(InfrastructureOperationError):
                normalize_operation("docker.container.remove", "docker", {"container_id": "e" * 12})
            with self.assertRaises(InfrastructureOperationError):
                normalize_operation("docker.inventory", "docker", {"argv": ["rm", "-f"]})
        popen.assert_not_called()
        runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
