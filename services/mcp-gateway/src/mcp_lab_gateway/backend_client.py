"""Bounded, dual-era MCP client for stdio backend processes."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from typing import Any

from mcp_lab_contracts import BackendSpec, BackendTransport


MAX_BACKEND_MESSAGE_BYTES = 4 * 1024 * 1024
MAX_BACKEND_QUEUED_MESSAGES = 32
MAX_DISCOVERED_TOOLS = 10_000


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant: {value}")


class BackendClientError(RuntimeError):
    """Base error for upstream MCP backend failures."""


class BackendUnavailableError(BackendClientError):
    """Raised when an upstream backend exits or cannot accept a request."""


class BackendTimeoutError(BackendClientError):
    """Raised when an upstream backend does not answer within its budget."""


class BackendProtocolError(BackendClientError):
    """Raised when an upstream backend violates the expected JSON-RPC shape."""


class BackendRpcError(BackendClientError):
    """A valid JSON-RPC error returned by an upstream backend."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


class StdioBackendClient:
    """One supervised stdio MCP connection.

    The client probes modern MCP with server/discover and falls back to the
    initialize handshake for legacy servers. Calls are serialized per process.
    The child receives PATH plus explicitly allowlisted non-secret variables.
    """

    MODERN_VERSION = "2026-07-28"
    LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
    MAX_DISCOVER_SECONDS = 2

    def __init__(self, spec: BackendSpec) -> None:
        if not isinstance(spec, BackendSpec) or spec.transport is not BackendTransport.STDIO:
            raise TypeError("StdioBackendClient requires a stdio BackendSpec")
        self.spec = spec
        self._lock = threading.Lock()
        self._responses: queue.Queue[str | BackendProtocolError | None] = queue.Queue(maxsize=MAX_BACKEND_QUEUED_MESSAGES)
        self._next_id = 0
        self._ignored_response_ids: set[int] = set()
        self._closed = False
        self.protocol_mode: str | None = None
        self.backend_protocol_version: str | None = None
        self.backend_server_info: dict[str, Any] = {}
        env = {"PATH": os.environ.get("PATH", os.defpath)}
        for name in spec.env_allowlist:
            if name in os.environ:
                env[name] = os.environ[name]
        try:
            self._process = subprocess.Popen(
                spec.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
                encoding="utf-8",
                errors="strict",
                bufsize=1,
                close_fds=True,
                shell=False,
                env=env,
            )
        except OSError as exc:
            raise BackendUnavailableError("could not start stdio backend") from exc

        self._reader = threading.Thread(
            target=self._read_stdout,
            name=f"mcp-backend-{spec.id}",
            daemon=True,
        )
        self._reader.start()
        try:
            self._negotiate()
            self.tools = self._load_tools()
        except BaseException:
            self.close()
            raise

    def _queue_response(self, response: str | BackendProtocolError | None) -> bool:
        while not self._closed:
            try:
                self._responses.put(response, timeout=0.1)
                return True
            except queue.Full:
                # Backpressure is intentional: a noisy backend must not grow
                # an unbounded in-memory response queue.
                continue
        return False

    def _read_stdout(self) -> None:
        try:
            assert self._process.stdout is not None
            while not self._closed:
                line = self._process.stdout.readline(MAX_BACKEND_MESSAGE_BYTES + 1)
                if line == "":
                    break
                if not line.endswith("\n") or len(line.encode("utf-8")) > MAX_BACKEND_MESSAGE_BYTES:
                    self._queue_response(BackendProtocolError("stdio backend message exceeds the 4 MiB limit or is unterminated"))
                    break
                if not self._queue_response(line):
                    break
        except (UnicodeDecodeError, OSError):
            self._queue_response(BackendProtocolError("stdio backend output is not valid UTF-8"))
        finally:
            self._queue_response(None)

    def _write_message(self, message: dict[str, Any]) -> None:
        if self._closed or self._process.poll() is not None:
            raise BackendUnavailableError("stdio backend is not running")
        try:
            assert self._process.stdin is not None
            self._process.stdin.write(json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
            self._process.stdin.write("\n")
            self._process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError, TypeError) as exc:
            raise BackendUnavailableError("stdio backend input pipe failed") from exc

    def _modern_meta(self) -> dict[str, Any]:
        return {
            "io.modelcontextprotocol/protocolVersion": self.MODERN_VERSION,
            "io.modelcontextprotocol/clientInfo": {"name": "mcp-lab-gateway", "version": "0.1.0"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }

    def _request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: int | None = None,
        fail_closed: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            request_params = dict(params)
            if self.protocol_mode == "modern" and method not in {"server/discover", "initialize"}:
                request_params["_meta"] = self._modern_meta()
            self._write_message({
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": request_params,
            })
            budget = timeout if timeout is not None else (
                self.spec.startup_timeout_seconds if method in {"server/discover", "initialize"} else self.spec.request_timeout_seconds
            )
            deadline = time.monotonic() + budget
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if fail_closed:
                        self.close()
                    else:
                        self._ignored_response_ids.add(request_id)
                    raise BackendTimeoutError(f"stdio backend timed out during {method}")
                try:
                    line = self._responses.get(timeout=remaining)
                except queue.Empty as exc:
                    if fail_closed:
                        self.close()
                    else:
                        self._ignored_response_ids.add(request_id)
                    raise BackendTimeoutError(f"stdio backend timed out during {method}") from exc
                if isinstance(line, BackendProtocolError):
                    self.close()
                    raise line
                if line is None:
                    self.close()
                    raise BackendUnavailableError("stdio backend closed its output stream")
                try:
                    response = json.loads(line, parse_constant=_reject_constant)
                except (json.JSONDecodeError, ValueError, RecursionError) as exc:
                    self.close()
                    raise BackendProtocolError("stdio backend returned invalid JSON") from exc
                if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
                    self.close()
                    raise BackendProtocolError("stdio backend returned an invalid JSON-RPC message")
                # Ignore a late reply to a timed-out legacy-probe request.
                response_id = response.get("id")
                if response_id in self._ignored_response_ids:
                    self._ignored_response_ids.discard(response_id)
                    continue
                # MCP servers may emit notifications while a request is in
                # flight. They do not complete the request.
                if "id" not in response:
                    continue
                if response_id != request_id:
                    self.close()
                    raise BackendProtocolError("stdio backend returned an unexpected response ID")
                break
            if "error" in response:
                error = response["error"]
                if not isinstance(error, dict):
                    raise BackendProtocolError("stdio backend returned a malformed JSON-RPC error")
                code = error.get("code")
                message = error.get("message", "upstream JSON-RPC error")
                if isinstance(code, bool) or not isinstance(code, int) or not isinstance(message, str):
                    raise BackendProtocolError("stdio backend returned a malformed JSON-RPC error")
                raise BackendRpcError(code, message[:512], error.get("data"))
            result = response.get("result")
            if not isinstance(result, dict):
                raise BackendProtocolError("stdio backend result must be an object")
            return result

    def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._write_message({
                "jsonrpc": "2.0",
                "method": method,
                "params": params or {},
            })

    def _initialize_legacy(self, version: str) -> None:
        result = self._request("initialize", {
            "protocolVersion": version,
            "capabilities": {},
            "clientInfo": {"name": "mcp-lab-gateway", "version": "0.1.0"},
        })
        if not isinstance(result.get("protocolVersion"), str) or not isinstance(result.get("serverInfo"), dict):
            raise BackendProtocolError("legacy backend initialize response is incomplete")
        self.protocol_mode = "legacy"
        self.backend_protocol_version = result["protocolVersion"]
        self.backend_server_info = result["serverInfo"]
        self._notify("notifications/initialized")

    def _negotiate(self) -> None:
        try:
            discovered = self._request(
                "server/discover",
                {"_meta": self._modern_meta()},
                timeout=min(self.MAX_DISCOVER_SECONDS, self.spec.startup_timeout_seconds),
                fail_closed=False,
            )
        except BackendTimeoutError:
            self._initialize_legacy("2025-06-18")
            return
        except BackendRpcError as exc:
            if exc.code in {-32601, -32602}:
                self._initialize_legacy("2025-06-18")
                return
            if exc.code == -32022 and isinstance(exc.data, dict):
                supported = exc.data.get("supported", [])
                if isinstance(supported, list):
                    legacy = next((v for v in self.LEGACY_VERSIONS if v in supported), None)
                    if legacy:
                        self._initialize_legacy(legacy)
                        return
            raise BackendProtocolError("upstream server/discover failed") from exc

        supported = discovered.get("supportedVersions")
        if not isinstance(supported, list) or any(not isinstance(item, str) for item in supported):
            raise BackendProtocolError("upstream server/discover returned an invalid supportedVersions list")
        if self.MODERN_VERSION in supported:
            meta = discovered.get("_meta", {})
            info = meta.get("io.modelcontextprotocol/serverInfo", {}) if isinstance(meta, dict) else {}
            self.protocol_mode = "modern"
            self.backend_protocol_version = self.MODERN_VERSION
            self.backend_server_info = info if isinstance(info, dict) else {}
            return
        legacy = next((version for version in self.LEGACY_VERSIONS if version in supported), None)
        if legacy:
            self._initialize_legacy(legacy)
            return
        raise BackendProtocolError("upstream server supports no compatible MCP protocol version")

    def _load_tools(self) -> tuple[dict[str, Any], ...]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        for _ in range(1000):
            params = {} if cursor is None else {"cursor": cursor}
            result = self._request("tools/list", params)
            page = result.get("tools")
            if not isinstance(page, list) or any(not isinstance(tool, dict) for tool in page):
                raise BackendProtocolError("stdio backend tools/list response is invalid")
            if len(tools) + len(page) > MAX_DISCOVERED_TOOLS:
                self.close()
                raise BackendProtocolError("stdio backend tool catalogue exceeds the 10000-tool limit")
            tools.extend(page)
            next_cursor = result.get("nextCursor")
            if next_cursor is None:
                return tuple(tools)
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                raise BackendProtocolError("stdio backend returned an invalid or repeated tools/list cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        raise BackendProtocolError("stdio backend tools/list exceeded the 1000-page safety limit")

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(name, str) or not name:
            raise ValueError("upstream tool name must be non-empty")
        if not isinstance(arguments, dict):
            raise ValueError("tool arguments must be an object")
        if timeout_seconds is not None and (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, int)
            or not 1 <= timeout_seconds <= 300
        ):
            raise ValueError("timeout_seconds must be between 1 and 300")
        return self._request(
            "tools/call",
            {"name": name, "arguments": arguments},
            timeout=timeout_seconds,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._process.stdin is not None:
                self._process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self._process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self._process.terminate()
            try:
                self._process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=1)
        if hasattr(self, "_reader") and self._reader is not threading.current_thread():
            self._reader.join(timeout=1)
        try:
            if self._process.stdout is not None:
                self._process.stdout.close()
        except (OSError, ValueError):
            pass
        if hasattr(self, "_reader") and self._reader is not threading.current_thread() and self._reader.is_alive():
            self._reader.join(timeout=1)

    def __enter__(self) -> "StdioBackendClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False
