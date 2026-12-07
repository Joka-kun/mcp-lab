"""Hardened execution mode regression coverage.

The production execution path is the Host Execution Broker. Direct Docker
execution exists only in an explicitly selected local development mode;
there is no implicit transition between the two and no fallback when the
broker is missing or unavailable.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab._process import ProcessResult
from mcp_lab.orchestrator import (
    EXECUTION_MODE_ENV,
    ExecutionModeError,
    _launch,
    execution_mode,
)


class ExecutionModeResolutionTests(unittest.TestCase):
    def test_unset_mode_defaults_to_broker(self):
        environment = {key: value for key, value in os.environ.items()
                       if key != EXECUTION_MODE_ENV}
        with patch.dict(os.environ, environment, clear=True):
            self.assertEqual(execution_mode(), "broker")

    def test_empty_mode_defaults_to_broker(self):
        with patch.dict(os.environ, {EXECUTION_MODE_ENV: "  "}):
            self.assertEqual(execution_mode(), "broker")

    def test_direct_mode_must_be_explicitly_selected(self):
        with patch.dict(os.environ, {EXECUTION_MODE_ENV: "direct"}):
            self.assertEqual(execution_mode(), "direct")

    def test_invalid_mode_value_is_a_hard_configuration_error(self):
        with patch.dict(os.environ, {EXECUTION_MODE_ENV: "docker"}):
            with self.assertRaisesRegex(ExecutionModeError, "must be 'broker' or 'direct'"):
                execution_mode()


class HardenedLaunchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def _clean_environment(self, **overrides):
        environment = {key: value for key, value in os.environ.items()
                       if key not in {EXECUTION_MODE_ENV, "MCP_LAB_BROKER_SOCKET"}}
        environment.update(overrides)
        return patch.dict(os.environ, environment, clear=True)

    def test_hardened_mode_without_a_broker_socket_is_an_explicit_error(self):
        with self._clean_environment():
            with patch("mcp_lab.docker_worker.launch") as launch:
                with self.assertRaisesRegex(ExecutionModeError, "requires the Host Execution Broker"):
                    _launch(
                        ["/usr/local/bin/python"], self.root, self.root,
                        image="fixture:latest", workspace_id="w", idempotency_key="k",
                    )
                launch.assert_not_called()

    def test_explicit_direct_mode_uses_the_docker_backend(self):
        with self._clean_environment(**{EXECUTION_MODE_ENV: "direct"}):
            with patch(
                "mcp_lab.docker_worker.launch",
                return_value=ProcessResult(0, "direct-ok\n", ""),
            ) as launch:
                result = _launch(
                    ["/usr/local/bin/python"], self.root, self.root,
                    image="fixture:latest",
                )
        self.assertEqual(result.stdout, "direct-ok\n")
        launch.assert_called_once()

    def test_unreachable_broker_never_falls_back_to_direct_execution(self):
        missing = self.root / "missing-broker.sock"
        with self._clean_environment(**{"MCP_LAB_BROKER_SOCKET": str(missing)}):
            with patch("mcp_lab.docker_worker.launch") as launch:
                with self.assertRaisesRegex(ExecutionModeError, "unavailable"):
                    _launch(
                        ["/usr/local/bin/python"], self.root, self.root,
                        image="fixture:latest", workspace_id="w", idempotency_key="k",
                        expected_tree="0" * 40,
                    )
                launch.assert_not_called()

    def test_broker_mode_routes_container_execution_through_the_broker(self):
        socket_path = self.root / "broker.sock"
        with self._clean_environment(**{"MCP_LAB_BROKER_SOCKET": str(socket_path)}):
            with patch("mcp_lab.orchestrator._launch_via_broker") as routed:
                with patch("mcp_lab.docker_worker.launch") as launch:
                    routed.return_value = ProcessResult(0, "brokered\n", "")
                    result = _launch(
                        ["/usr/local/bin/python"], self.root, self.root,
                        image="fixture:latest", workspace_id="w", idempotency_key="k",
                    )
        self.assertEqual(result.stdout, "brokered\n")
        routed.assert_called_once()
        launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
