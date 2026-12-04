"""Bounded, SDK-independent MCP client for stdio backend processes."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from typing import Any

from mcp_lab_contracts import BackendSpec, BackendTransport


class BackendClientError(RuntimeError):
    """Base error for upstream MCP backend failures."""


class BackendUnavailableError(BackendClientError):
    """Raised when an upstream backend exits or cannot accept a request."""


class BackendTimeoutError(BackendClientError):
    """Raised when an upstream backend does not answer within its budget."""


class BackendProtocolError(BackendClientError):
    """Raised when an upstream backend violates the expected JSON-RPC shape."""


class StdioBackendClient:
    """One supervised stdio MCP connection.

    Calls are serialized per backend process. The gateway starts one client per
    backend per gateway process. No shell is used and the child receives only
    PATH plus explicitly allowlisted environment variables.
    """

    PROTOCOL_VERSION = "2025-06-18"

    def __init__(self, spec: BackendSpec) -> None:
        if not isinstance(spec, BackendSpec) or spec.transport is not BackendTransport.STDIO:
            raise TypeError("StdioBackendClient requires a stdio BackendSpec")
        self.spec = spec
        self._lock = threading.Lock()
        self._responses: queue.Queue[str | None] = queue.Queue()
        self._next_id = 0
        self._closed = False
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
            self._initialize()
            self.tools = self._load_tools()
        except BaseException:
            self.close()
            raise

    def _read_stdout(self) -> None:
        try:
            assert self._process.stdout is not None
            for line in self._process.stdout:
                self._responses.put(line)
        finally:
            self._responses.put(None)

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

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            self._write_message({
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            })
            timeout = self.spec.startup_timeout_seconds if method == "initialize" else self.spec.request_timeout_seconds
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BackendTimeoutError(f"stdio backend timed out during {method}")
                try:
                    line = self._responses.get(timeout=remaining)
                except queue.Empty as exc:
                    self.close()
                    raise BackendTimeoutError(f"stdio backend timed out during {method}") from exc
                if line is None:
                    self.close()
                    raise BackendUnavailableError("stdio backend closed its output stream")
                try:
                    response = json.loads(line)
                except json.JSONDecodeError as exc:
                    self.close()
                    raise BackendProtocolError("stdio backend returned invalid JSON") from exc
                if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
                    self.close()
                    raise BackendProtocolError("stdio backend returned an invalid JSON-RPC message")
                # MCP servers may emit notifications while a request is in
                # flight. They do not complete the request and are ignored by
                # this initial adapter; server-initiated requests are rejected.
                if "id" not in response:
                    continue
                if response.get("id") != request_id:
                    self.close()
                    raise BackendProtocolError("stdio backend returned an unexpected response ID")
                break
            if "error" in response:
                error = response["error"]
                message = error.get("message", "upstream JSON-RPC error") if isinstance(error, dict) else "upstream JSON-RPC error"
                raise BackendProtocolError(str(message)[:512])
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

    def _initialize(self) -> None:
        result = self._request("initialize", {
            "protocolVersion": self.PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "mcp-lab-gateway", "version": "0.1.0"},
        })
        if not isinstance(result.get("protocolVersion"), str) or not isinstance(result.get("serverInfo"), dict):
            raise BackendProtocolError("stdio backend initialize response is incomplete")
        self.backend_protocol_version = result["protocolVersion"]
        self.backend_server_info = result["serverInfo"]
        self._notify("notifications/initialized")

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
            tools.extend(page)
            next_cursor = result.get("nextCursor")
            if next_cursor is None:
                return tuple(tools)
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                raise BackendProtocolError("stdio backend returned an invalid or repeated tools/list cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        raise BackendProtocolError("stdio backend tools/list exceeded the 1000-page safety limit")

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(name, str) or not name:
            raise ValueError("upstream tool name must be non-empty")
        if not isinstance(arguments, dict):
            raise ValueError("tool arguments must be an object")
        return self._request("tools/call", {"name": name, "arguments": arguments})

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._process.stdin is not None:
                self._process.stdin.close()
        except OSError:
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

    def __enter__(self) -> "StdioBackendClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False
