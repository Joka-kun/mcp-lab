from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.infrastructure_executor import (
    ERROR_NONZERO_EXIT,
    ERROR_OUTPUT_LIMIT,
    ERROR_TIMEOUT,
    ERROR_UNKNOWN_OPERATION,
    ERROR_UNSUPPORTED_PROTOCOL,
    EXECUTOR_PROTOCOL_VERSION,
    ExecutorProtocolError,
    ExecutorRequest,
    ExecutorResponse,
    decode_request,
    decode_response,
    encode_request,
    encode_response,
    local_process_environment,
    resolve_executable,
    run_request,
    validate_request,
    validate_response,
)
from mcp_lab.infrastructure_local import LocalProcessAdapter
from mcp_lab.infrastructure_operations import InfrastructureOperationError
from mcp_lab.infrastructure_state import register_target, set_target_permissions


def _request(**overrides):
    fields = {
        "protocol": EXECUTOR_PROTOCOL_VERSION,
        "operation": "docker.inventory",
        "arguments": {},
        "timeout_seconds": 8,
        "max_output_bytes": 4096,
    }
    fields.update(overrides)
    return fields


class ExecutorProtocolTests(unittest.TestCase):
    def test_valid_request_round_trips_through_the_wire(self):
        request = ExecutorRequest(
            operation="docker.container.stop",
            arguments={"container_id": "a" * 64},
            timeout_seconds=20,
            max_output_bytes=16 * 1024,
        )
        decoded = decode_request(encode_request(request))
        self.assertEqual(decoded.operation, "docker.container.stop")
        self.assertEqual(decoded.arguments, {"container_id": "a" * 64})
        self.assertEqual(decoded.timeout_seconds, 20.0)
        self.assertEqual(decoded.max_output_bytes, 16 * 1024)

    def test_unknown_fields_are_rejected(self):
        with self.assertRaisesRegex(ExecutorProtocolError, "unknown fields"):
            validate_request(_request(shell="rm -rf /", extra=1))

    def test_wrong_protocol_version_is_rejected(self):
        with self.assertRaises(ExecutorProtocolError) as caught:
            validate_request(_request(protocol=2))
        self.assertEqual(caught.exception.code, ERROR_UNSUPPORTED_PROTOCOL)

    def test_missing_protocol_is_rejected(self):
        with self.assertRaisesRegex(ExecutorProtocolError, "protocol"):
            validate_request({"operation": "docker.inventory"})

    def test_non_object_request_is_rejected(self):
        for value in ("text", 42, ["docker.inventory"], None):
            with self.assertRaises(ExecutorProtocolError):
                decode_request(json.dumps(value))

    def test_wire_limits_and_utf8_errors_are_typed_for_both_directions(self):
        for decoder, limit, code in (
            (decode_request, 64 * 1024, "invalid_request"),
            (decode_response, 512 * 1024, "invalid_response"),
        ):
            for raw, message in (
                (b"\xff" * (limit + 1), "exceeds"),
                ("é" * (limit // 2 + 1), "exceeds"),
                (b"\xff", "not valid UTF-8"),
                ("\ud800", "not valid UTF-8"),
            ):
                with self.subTest(decoder=decoder.__name__, message=message):
                    with self.assertRaisesRegex(ExecutorProtocolError, message) as caught:
                        decoder(raw)
                    self.assertEqual(caught.exception.code, code)

    def test_wire_bytes_roundtrip_and_exact_limit(self):
        request = json.dumps(_request()).encode("utf-8")
        response = encode_response(ExecutorResponse(True, {"stdout": "é"}, None, None)).encode("utf-8")
        self.assertEqual(decode_request(request).operation, "docker.inventory")
        self.assertEqual(decode_response(response).result, {"stdout": "é"})
        self.assertEqual(decode_request(request.ljust(64 * 1024, b" ")).operation, "docker.inventory")
        self.assertEqual(decode_response(response.ljust(512 * 1024, b" ")).result, {"stdout": "é"})

    def test_invalid_json_is_rejected(self):
        with self.assertRaisesRegex(ExecutorProtocolError, "not valid JSON"):
            decode_request("{not json")

    def test_oversized_request_is_rejected(self):
        payload = _request()
        payload["arguments"] = {"image": "x" * 70000}
        with self.assertRaisesRegex(ExecutorProtocolError, "exceeds"):
            validate_request(payload)

    def test_null_byte_in_operation_is_rejected(self):
        with self.assertRaisesRegex(ExecutorProtocolError, "null byte"):
            validate_request(
                {"protocol": EXECUTOR_PROTOCOL_VERSION, "operation": "docker.inv\x00entory"}
            )

    def test_unknown_operation_is_rejected(self):
        with self.assertRaises(ExecutorProtocolError) as caught:
            validate_request({"protocol": EXECUTOR_PROTOCOL_VERSION, "operation": "docker.nope"})
        self.assertEqual(caught.exception.code, ERROR_UNKNOWN_OPERATION)

    def test_non_object_arguments_are_rejected(self):
        with self.assertRaisesRegex(ExecutorProtocolError, "arguments"):
            validate_request(
                {
                    "protocol": EXECUTOR_PROTOCOL_VERSION,
                    "operation": "docker.inventory",
                    "arguments": [],
                }
            )

    def test_timeout_and_output_bounds_are_enforced(self):
        with self.assertRaisesRegex(ExecutorProtocolError, "timeout_seconds"):
            validate_request(_request(timeout_seconds=0))
        with self.assertRaisesRegex(ExecutorProtocolError, "timeout_seconds"):
            validate_request(_request(timeout_seconds=True))
        with self.assertRaisesRegex(ExecutorProtocolError, "max_output_bytes"):
            validate_request(_request(max_output_bytes=-1))
        with self.assertRaisesRegex(ExecutorProtocolError, "max_output_bytes"):
            validate_request(_request(max_output_bytes=10**9))

    def test_timeout_validation_rejects_extreme_numbers_without_overflow(self):
        for timeout in (10**1000, -(10**1000), float("nan"), float("inf"),
                        -float("inf"), True, False, 0, -0.5, 3601):
            with self.subTest(timeout_type=type(timeout).__name__):
                request = _request(timeout_seconds=timeout)
                for validate in (validate_request, lambda value: decode_request(json.dumps(value))):
                    with self.assertRaisesRegex(ExecutorProtocolError, "timeout_seconds"):
                        validate(request)
        for timeout in (0.25, 1, 3600):
            with self.subTest(timeout=timeout):
                request = _request(timeout_seconds=timeout)
                self.assertEqual(validate_request(request).timeout_seconds, float(timeout))
                self.assertEqual(decode_request(json.dumps(request)).timeout_seconds, float(timeout))

    def test_valid_response_round_trips(self):
        response = ExecutorResponse(
            ok=True, result={"returncode": 0, "stdout": "ok"}, error_code=None, error=None
        )
        decoded = decode_response(encode_response(response))
        self.assertTrue(decoded.ok)
        self.assertEqual(decoded.result, {"returncode": 0, "stdout": "ok"})

    def test_failed_response_round_trips(self):
        response = ExecutorResponse(ok=False, result=None, error_code=ERROR_TIMEOUT, error="timed out")
        decoded = decode_response(encode_response(response))
        self.assertFalse(decoded.ok)
        self.assertEqual(decoded.error_code, ERROR_TIMEOUT)

    def test_success_response_with_error_is_rejected(self):
        with self.assertRaisesRegex(ExecutorProtocolError, "must not carry an error"):
            validate_response(
                {
                    "protocol": EXECUTOR_PROTOCOL_VERSION,
                    "ok": True,
                    "result": {},
                    "error_code": "x",
                    "error": "y",
                }
            )

    def test_failed_response_with_result_is_rejected(self):
        with self.assertRaisesRegex(ExecutorProtocolError, "must not carry a result"):
            validate_response(
                {
                    "protocol": EXECUTOR_PROTOCOL_VERSION,
                    "ok": False,
                    "result": {"a": 1},
                    "error_code": "x",
                    "error": None,
                }
            )

    def test_resolve_executable_rejects_blank_and_null(self):
        self.assertEqual(
            resolve_executable("docker", executable="/usr/bin/docker"), "/usr/bin/docker"
        )
        with self.assertRaises(ExecutorProtocolError):
            resolve_executable("docker", executable="")
        with self.assertRaises(ExecutorProtocolError):
            resolve_executable("docker", executable="/usr/bin/\x00docker")


class RunBoundariesTests(unittest.TestCase):
    def _run(self, request, executable, argv):
        return run_request(
            request,
            executable=executable,
            argv=argv,
            cwd=Path(tempfile.gettempdir()),
            environment={"PATH": "/usr/bin:/bin", "HOME": str(Path(tempfile.gettempdir()))},
        )

    def test_timeout_is_mapped(self):
        response = self._run(
            ExecutorRequest(
                operation="docker.inventory", arguments={}, timeout_seconds=0.2, max_output_bytes=4096
            ),
            "/bin/sleep",
            ["1"],
        )
        self.assertFalse(response.ok)
        self.assertEqual(response.error_code, ERROR_TIMEOUT)

    def test_output_limit_is_mapped(self):
        response = self._run(
            ExecutorRequest(
                operation="docker.inventory", arguments={}, timeout_seconds=10, max_output_bytes=64
            ),
            "/bin/sh",
            ["-c", "seq 1 200000"],
        )
        self.assertFalse(response.ok)
        self.assertEqual(response.error_code, ERROR_OUTPUT_LIMIT)

    def test_nonzero_exit_is_mapped(self):
        response = self._run(
            ExecutorRequest(
                operation="docker.inventory", arguments={}, timeout_seconds=10, max_output_bytes=4096
            ),
            "/bin/false",
            [],
        )
        self.assertFalse(response.ok)
        self.assertEqual(response.error_code, ERROR_NONZERO_EXIT)

    def test_nonzero_exit_long_stderr_round_trips(self):
        response = self._run(
            ExecutorRequest("docker.inventory", {}, 10, 4096),
            "/bin/sh",
            ["-c", "printf '%0600d' 0 >&2; exit 7"],
        )
        self.assertFalse(response.ok)
        self.assertEqual(response.error_code, ERROR_NONZERO_EXIT)
        self.assertEqual(len(response.error), 512)
        self.assertTrue(response.error.startswith("exit code 7: "))
        self.assertEqual(decode_response(encode_response(response)), response)

    def test_success_returns_stdout(self):
        response = self._run(
            ExecutorRequest(
                operation="docker.inventory", arguments={}, timeout_seconds=10, max_output_bytes=4096
            ),
            "/bin/echo",
            ["hello"],
        )
        self.assertTrue(response.ok)
        self.assertIn("hello", response.result["stdout"])


class EnvironmentPolicyTests(unittest.TestCase):

    def setUp(self) -> None:
        super().setUp()
        temporary = tempfile.TemporaryDirectory(prefix="mcp-lab-home-")
        self.addCleanup(temporary.cleanup)
        patcher = patch.dict(os.environ, {"HOME": temporary.name})
        patcher.start()
        self.addCleanup(patcher.stop)
    def test_only_absolute_docker_config_is_inherited(self):
        for config in ("", "relative", "/absolute/config"):
            with self.subTest(config=config), patch.dict(
                os.environ, {"DOCKER_CONFIG": config, "SSH_AUTH_SOCK": "/tmp/agent",
                             "UNRELATED_TOKEN": "fixture"}, clear=True,
            ):
                expected = {
                    "PATH": "/usr/bin:/bin:/usr/local/bin",
                    "HOME": str(Path.home()), "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8",
                }
                if config.startswith("/"):
                    expected["DOCKER_CONFIG"] = config
                self.assertEqual(local_process_environment(), expected)
                self.assertEqual(LocalProcessAdapter("docker")._environment_or_default(), expected)

    def test_explicit_local_environment_is_not_replaced(self):
        override = {}
        self.assertIs(LocalProcessAdapter("docker", environment=override)._environment_or_default(), override)


class LocalAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")
        self.target = set_target_permissions(
            self.target.id,
            ["docker.inventory", "docker.container.stop", "docker.container.remove"],
        )

    def test_invalid_provider_is_rejected(self):
        with self.assertRaises(InfrastructureOperationError):
            LocalProcessAdapter("quantum")

    def test_execute_runs_fixed_argv_and_returns_stdout(self):
        adapter = LocalProcessAdapter("docker", executable="/bin/echo", cwd=Path(tempfile.gettempdir()))
        result = adapter.execute(self.target, "docker.container.stop", {"container_id": "a" * 64})
        self.assertEqual(result["operation_id"], "docker.container.stop")
        self.assertEqual(result["returncode"], 0)
        self.assertIn("stop", result["stdout"])
        self.assertIn("a" * 64, result["stdout"])

    def test_execute_maps_nonzero_exit_to_typed_error(self):
        adapter = LocalProcessAdapter("docker", executable="/bin/false", cwd=Path(tempfile.gettempdir()))
        with self.assertRaisesRegex(InfrastructureOperationError, "nonzero_exit"):
            adapter.execute(self.target, "docker.container.stop", {"container_id": "b" * 64})

    def test_hostile_arguments_are_rejected_before_running(self):
        adapter = LocalProcessAdapter("docker", executable="/bin/echo", cwd=Path(tempfile.gettempdir()))
        with self.assertRaises(InfrastructureOperationError):
            adapter.execute(self.target, "docker.container.stop", {"container_id": "a; rm -rf / #"})
        with self.assertRaises(InfrastructureOperationError):
            adapter.execute(
                self.target, "docker.container.stop", {"container_id": "a" * 64, "extra": "x"}
            )

    def test_reconcile_reports_unknown_effect(self):
        adapter = LocalProcessAdapter("docker", executable="/bin/echo", cwd=Path(tempfile.gettempdir()))
        observation = adapter.reconcile(
            self.target, "docker.container.stop", {"container_id": "c" * 64}
        )
        self.assertIsNone(observation["effect_observed"])
        self.assertEqual(observation["operation_id"], "docker.container.stop")


class LocalAdapterControlPlaneTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")
        self.target = set_target_permissions(self.target.id, ["docker.inventory"])
        import mcp_lab.infrastructure_control as control

        self._previous = control._ADAPTERS.get("docker")
        control._ADAPTERS["docker"] = LocalProcessAdapter(
            "docker", executable="/bin/echo", cwd=Path(tempfile.gettempdir())
        )

        def restore():
            if self._previous is None:
                control._ADAPTERS.pop("docker", None)
            else:
                control._ADAPTERS["docker"] = self._previous

        self.addCleanup(restore)

    def test_registered_local_adapter_executes_through_the_plan(self):
        from mcp_lab.infrastructure_control import execute_operation_plan, prepare_operation

        plan = prepare_operation(self.target.id, "docker.inventory", {}, "local-exec-0001")
        self.assertEqual(plan.status, "confirmed")
        result = execute_operation_plan(plan.id)
        self.assertEqual(result.status, "completed")
        self.assertFalse(result.reused)
        self.assertIn("ps", result.result["stdout"])


if __name__ == "__main__":
    unittest.main()