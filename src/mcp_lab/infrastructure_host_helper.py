"""Forced-command host helper for remote infrastructure targets.

The helper is an ordinary bundled executable, not a resident service. OpenSSH
runs it as the forced command for a target's dedicated key; it reads exactly one
versioned JSON request from stdin, validates the protocol version, operation ID
and typed arguments, selects the fixed executable/argv for that operation, runs
it under the shared bounded process runner, and writes one versioned JSON
response to stdout. It rejects PTY, forwarding and any extra command text.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import BinaryIO, TextIO

from mcp_lab.infrastructure_executor import (
    ERROR_INVALID_REQUEST,
    _MAX_REQUEST_BYTES,
    ExecutorProtocolError,
    ExecutorResponse,
    decode_request,
    encode_response,
    resolve_executable,
    run_request,
)
from mcp_lab.infrastructure_operations import (
    InfrastructureOperationError,
    normalize_operation,
    operation_definition,
)

_MAX_ERROR_TEXT = 512


def _host_environment() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/sbin:/usr/sbin",
        "HOME": os.environ.get("HOME") or "/",
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
    }


def _failure(code: str, message: str) -> ExecutorResponse:
    return ExecutorResponse(ok=False, result=None, error_code=code, error=message[:_MAX_ERROR_TEXT])


def handle_request(
    raw: str | bytes,
    *,
    executable_resolver=resolve_executable,
    cwd: Path | None = None,
    environment: dict[str, str] | None = None,
) -> ExecutorResponse:
    """Validate one wire request and run it; never raises for protocol errors."""
    try:
        request = decode_request(raw)
    except ExecutorProtocolError as exc:
        return _failure(exc.code, str(exc))
    try:
        definition = operation_definition(request.operation)
        _definition, normalized, _scope = normalize_operation(
            request.operation, definition.provider, request.arguments
        )
    except InfrastructureOperationError as exc:
        return _failure("invalid_arguments", str(exc))
    argv = definition.build_argv(normalized)
    if definition.provider in {"linux", "network"}:
        # A Linux or network operation's argv is the full command; its first
        # element is the fixed executable (ps, systemctl, journalctl, df,
        # uname, ip, ping, cat), there is no single per-provider binary.
        executable, argv = argv[0], argv[1:]
    else:
        try:
            executable = executable_resolver(definition.provider)
        except ExecutorProtocolError as exc:
            return _failure(exc.code, str(exc))
    return run_request(
        request,
        executable=executable,
        argv=argv,
        cwd=cwd if cwd is not None else Path.home(),
        environment=environment if environment is not None else _host_environment(),
    )


def main(
    argv: list[str] | None = None,
    *,
    stdin: TextIO | BinaryIO | None = None,
    stdout: TextIO | None = None,
    environ: dict[str, str] | None = None,
) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    input_stream = getattr(sys.stdin, "buffer", sys.stdin) if stdin is None else stdin
    output_stream: TextIO = sys.stdout if stdout is None else stdout
    env = os.environ if environ is None else environ
    # A forced-command helper receives exactly one JSON request on stdin and no
    # command text. Reject anything else before reading the request body.
    original_command = env.get("SSH_ORIGINAL_COMMAND", "")
    if arguments or original_command.strip():
        output_stream.write(
            encode_response(
                _failure(
                    ERROR_INVALID_REQUEST,
                    "host helper accepts no command text; send one JSON request on stdin",
                )
            )
        )
        return 1
    raw = input_stream.read(_MAX_REQUEST_BYTES + 1)
    if len(raw) > _MAX_REQUEST_BYTES:
        response = _failure(ERROR_INVALID_REQUEST, f"request exceeds {_MAX_REQUEST_BYTES} bytes")
    else:
        response = handle_request(raw)
    output_stream.write(encode_response(response))
    return 0 if response.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())