"""Versioned, bounded JSON executor protocol for infrastructure operations.

The protocol is the single typed contract between MCP Lab Core and an executor
(a local process or a remote forced-command host helper). A request carries the
protocol version, a registered operation ID, typed arguments and the finite
deadline/output budget drawn from the operation catalogue. The response carries
the protocol version, an outcome flag and either a bounded result or a bounded
error code and message.

The schema is intentionally small and strict: unknown fields, wrong types,
hostile encodings and oversized payloads are rejected before any process starts.
Caller input never becomes a shell command; the executor selects fixed argv.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp_lab._process import ProcessRunnerError, run_bounded_process
from mcp_lab.infrastructure_operations import (
    InfrastructureOperationError,
    operation_definition,
)

EXECUTOR_PROTOCOL_VERSION = 1

_MAX_REQUEST_BYTES = 64 * 1024
_MAX_RESPONSE_BYTES = 512 * 1024
_MAX_TIMEOUT_SECONDS = 3600.0
_MAX_OUTPUT_BYTES = 4 * 1024 * 1024
_MAX_ERROR_TEXT = 512
_REQUEST_FIELDS = frozenset(
    {"protocol", "operation", "arguments", "timeout_seconds", "max_output_bytes"}
)
_RESPONSE_FIELDS = frozenset({"protocol", "ok", "result", "error_code", "error"})

# Error codes returned in a response or raised as InfrastructureOperationError.
ERROR_INVALID_REQUEST = "invalid_request"
ERROR_UNSUPPORTED_PROTOCOL = "unsupported_protocol"
ERROR_UNKNOWN_OPERATION = "unknown_operation"
ERROR_INVALID_ARGUMENTS = "invalid_arguments"
ERROR_EXECUTABLE_MISSING = "executable_missing"
ERROR_TIMEOUT = "timeout"
ERROR_OUTPUT_LIMIT = "output_limit"
ERROR_PROCESS = "process_error"
ERROR_NONZERO_EXIT = "nonzero_exit"
ERROR_INVALID_RESPONSE = "invalid_response"


class ExecutorProtocolError(InfrastructureOperationError):
    """A request or response violates the versioned executor protocol."""

    def __init__(self, message: str, *, code: str = ERROR_INVALID_REQUEST) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ExecutorRequest:
    operation: str
    arguments: dict[str, Any]
    timeout_seconds: float
    max_output_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol": EXECUTOR_PROTOCOL_VERSION,
            "operation": self.operation,
            "arguments": self.arguments,
            "timeout_seconds": self.timeout_seconds,
            "max_output_bytes": self.max_output_bytes,
        }


@dataclass(frozen=True, slots=True)
class ExecutorResponse:
    ok: bool
    result: dict[str, Any] | None
    error_code: str | None
    error: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol": EXECUTOR_PROTOCOL_VERSION,
            "ok": self.ok,
            "result": self.result,
            "error_code": self.error_code,
            "error": self.error,
        }


def _bounded_string(value: Any, *, field: str, limit: int) -> str:
    if not isinstance(value, str):
        raise ExecutorProtocolError(f"{field} must be a string", code=ERROR_INVALID_REQUEST)
    if "\x00" in value:
        raise ExecutorProtocolError(f"{field} contains a null byte", code=ERROR_INVALID_REQUEST)
    if len(value) > limit:
        raise ExecutorProtocolError(f"{field} exceeds {limit} characters", code=ERROR_INVALID_REQUEST)
    return value


def validate_request(payload: Any) -> ExecutorRequest:
    """Strictly validate one decoded request object; reject anything else."""
    if not isinstance(payload, dict):
        raise ExecutorProtocolError("request must be a JSON object", code=ERROR_INVALID_REQUEST)
    unknown = set(payload) - _REQUEST_FIELDS
    if unknown:
        raise ExecutorProtocolError(
            "request contains unknown fields: " + ", ".join(sorted(unknown)),
            code=ERROR_INVALID_REQUEST,
        )
    if "protocol" not in payload:
        raise ExecutorProtocolError("request is missing the protocol version", code=ERROR_INVALID_REQUEST)
    protocol = payload["protocol"]
    if not isinstance(protocol, int) or isinstance(protocol, bool) or protocol != EXECUTOR_PROTOCOL_VERSION:
        raise ExecutorProtocolError(
            f"unsupported executor protocol version {protocol!r}",
            code=ERROR_UNSUPPORTED_PROTOCOL,
        )
    operation = _bounded_string(payload.get("operation"), field="operation", limit=128)
    arguments = payload.get("arguments", {})
    if not isinstance(arguments, dict):
        raise ExecutorProtocolError("arguments must be a JSON object", code=ERROR_INVALID_ARGUMENTS)
    for key, value in arguments.items():
        _bounded_string(key, field="argument name", limit=128)
        if isinstance(value, str):
            _bounded_string(value, field=f"argument {key}", limit=_MAX_ERROR_TEXT * 4)
    timeout = payload.get("timeout_seconds")
    if timeout is None:
        timeout = _MAX_TIMEOUT_SECONDS
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < timeout <= _MAX_TIMEOUT_SECONDS
    ):
        raise ExecutorProtocolError(
            "timeout_seconds must be positive and at most "
            f"{_MAX_TIMEOUT_SECONDS:g}",
            code=ERROR_INVALID_REQUEST,
        )
    output_limit = payload.get("max_output_bytes")
    if output_limit is None:
        output_limit = _MAX_OUTPUT_BYTES
    if (
        isinstance(output_limit, bool)
        or not isinstance(output_limit, int)
        or output_limit <= 0
        or output_limit > _MAX_OUTPUT_BYTES
    ):
        raise ExecutorProtocolError(
            f"max_output_bytes must be a positive integer at most {_MAX_OUTPUT_BYTES}",
            code=ERROR_INVALID_REQUEST,
        )
    # The operation must exist and accept exactly these typed arguments.
    try:
        operation_definition(operation)
    except InfrastructureOperationError as exc:
        raise ExecutorProtocolError(str(exc), code=ERROR_UNKNOWN_OPERATION) from exc
    return ExecutorRequest(
        operation=operation,
        arguments=arguments,
        timeout_seconds=float(timeout),
        max_output_bytes=int(output_limit),
    )


def _decode_wire_text(raw: str | bytes, *, kind: str, limit: int, code: str) -> str:
    """Check the wire budget before decoding bytes; never re-encode decoded bytes."""
    if not isinstance(raw, (str, bytes)):
        raise ExecutorProtocolError(f"{kind} must be text or bytes", code=code)
    if len(raw) > limit:
        raise ExecutorProtocolError(f"{kind} exceeds {limit} bytes", code=code)
    try:
        if isinstance(raw, bytes):
            return raw.decode("utf-8")
        if len(raw.encode("utf-8")) > limit:
            raise ExecutorProtocolError(f"{kind} exceeds {limit} bytes", code=code)
    except UnicodeError as exc:
        raise ExecutorProtocolError(f"{kind} is not valid UTF-8", code=code) from exc
    return raw


def decode_request(raw: str | bytes) -> ExecutorRequest:
    raw = _decode_wire_text(raw, kind="request", limit=_MAX_REQUEST_BYTES, code=ERROR_INVALID_REQUEST)
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ExecutorProtocolError("request is not valid JSON", code=ERROR_INVALID_REQUEST) from exc
    return validate_request(payload)


def encode_request(request: ExecutorRequest) -> str:
    return json.dumps(request.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def validate_response(payload: Any) -> ExecutorResponse:
    if not isinstance(payload, dict):
        raise ExecutorProtocolError("response must be a JSON object", code=ERROR_INVALID_RESPONSE)
    unknown = set(payload) - _RESPONSE_FIELDS
    if unknown:
        raise ExecutorProtocolError(
            "response contains unknown fields: " + ", ".join(sorted(unknown)),
            code=ERROR_INVALID_RESPONSE,
        )
    protocol = payload.get("protocol")
    if not isinstance(protocol, int) or isinstance(protocol, bool) or protocol != EXECUTOR_PROTOCOL_VERSION:
        raise ExecutorProtocolError(
            f"unsupported executor protocol version {protocol!r}",
            code=ERROR_UNSUPPORTED_PROTOCOL,
        )
    ok = payload.get("ok")
    if not isinstance(ok, bool):
        raise ExecutorProtocolError("response ok must be a boolean", code=ERROR_INVALID_RESPONSE)
    result = payload.get("result")
    error_code = payload.get("error_code")
    error = payload.get("error")
    if ok:
        if not isinstance(result, dict):
            raise ExecutorProtocolError(
                "a successful response must carry an object result", code=ERROR_INVALID_RESPONSE
            )
        if error_code is not None or error is not None:
            raise ExecutorProtocolError(
                "a successful response must not carry an error", code=ERROR_INVALID_RESPONSE
            )
        return ExecutorResponse(ok=True, result=result, error_code=None, error=None)
    if result is not None:
        raise ExecutorProtocolError(
            "a failed response must not carry a result", code=ERROR_INVALID_RESPONSE
        )
    if error_code is not None:
        _bounded_string(error_code, field="error_code", limit=64)
    if error is not None:
        _bounded_string(error, field="error", limit=_MAX_ERROR_TEXT)
    return ExecutorResponse(ok=False, result=None, error_code=error_code, error=error)


def decode_response(raw: str | bytes) -> ExecutorResponse:
    raw = _decode_wire_text(raw, kind="response", limit=_MAX_RESPONSE_BYTES, code=ERROR_INVALID_RESPONSE)
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ExecutorProtocolError("response is not valid JSON", code=ERROR_INVALID_RESPONSE) from exc
    return validate_response(payload)


def encode_response(response: ExecutorResponse) -> str:
    return json.dumps(response.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def local_process_environment() -> dict[str, str]:
    """Return a minimal isolated environment for local fixed-argv execution."""
    environment = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(Path.home()),
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
    }
    docker_config = os.environ.get("DOCKER_CONFIG")
    if docker_config and Path(docker_config).is_absolute():
        environment["DOCKER_CONFIG"] = docker_config
    return environment


def resolve_executable(provider: str, executable: str | None = None) -> str:
    """Return a fixed executable path for a provider, never a shell string."""
    if executable is not None:
        if not isinstance(executable, str) or not executable or "\x00" in executable:
            raise ExecutorProtocolError(
                "executor executable must be a non-empty path", code=ERROR_EXECUTABLE_MISSING
            )
        return executable
    resolved = shutil.which(provider, path="/usr/bin:/bin:/usr/local/bin")
    if not resolved:
        raise ExecutorProtocolError(
            f"no {provider} executable is available on the fixed PATH",
            code=ERROR_EXECUTABLE_MISSING,
        )
    return resolved


def run_request(
    request: ExecutorRequest,
    *,
    executable: str,
    argv: list[str],
    cwd: Path,
    environment: dict[str, str],
) -> ExecutorResponse:
    """Run one validated request as fixed argv under the shared bounded runner."""
    try:
        result = run_bounded_process(
            [executable, *argv],
            cwd=cwd,
            environment=environment,
            timeout_seconds=request.timeout_seconds,
            max_total_output_bytes=request.max_output_bytes,
        )
    except ProcessRunnerError as exc:
        code = {
            "timeout": ERROR_TIMEOUT,
            "output_limit": ERROR_OUTPUT_LIMIT,
        }.get(exc.kind, ERROR_PROCESS)
        return ExecutorResponse(ok=False, result=None, error_code=code, error=str(exc)[:_MAX_ERROR_TEXT])
    if result.returncode != 0:
        return ExecutorResponse(
            ok=False,
            result=None,
            error_code=ERROR_NONZERO_EXIT,
            error=f"exit code {result.returncode}: {result.stderr.strip()}"[:_MAX_ERROR_TEXT],
        )
    return ExecutorResponse(
        ok=True,
        result={"returncode": 0, "stdout": result.stdout},
        error_code=None,
        error=None,
    )