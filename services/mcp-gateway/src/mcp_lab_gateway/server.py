"""Minimal MCP stdio server adapter over the SDK-independent gateway core."""
from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from mcp_lab_auth import Principal
from .gateway import GatewayError, MCPGateway

SUPPORTED_PROTOCOLS = {"2025-06-18", "2025-03-26", "2024-11-05"}
SERVER_PROTOCOL_VERSION = "2025-06-18"
MAX_MESSAGE_BYTES = 4 * 1024 * 1024


def _parse_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant: {value}")


class MCPStdioServer:
    """Line-delimited JSON-RPC server exposing one principal's public tools."""

    def __init__(
        self,
        gateway: MCPGateway,
        principal: Principal,
        input_stream: TextIO | None = None,
        output_stream: TextIO | None = None,
        error_stream: TextIO | None = None,
    ) -> None:
        if not isinstance(gateway, MCPGateway):
            raise TypeError("gateway must be an MCPGateway")
        if not isinstance(principal, Principal):
            raise TypeError("principal must be a Principal")
        self.gateway = gateway
        self.principal = principal
        self.input_stream = input_stream or sys.stdin
        self.output_stream = output_stream or sys.stdout
        self.error_stream = error_stream or sys.stderr
        self._initialized = False

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }

    @staticmethod
    def _tool_error(message: str) -> dict[str, Any]:
        return {
            "content": [{"type": "text", "text": message[:1024]}],
            "isError": True,
        }

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return self._error(None, -32600, "Invalid Request")
        request_id = message.get("id")
        has_id = "id" in message
        method = message.get("method")
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
            return self._error(request_id, -32600, "Invalid Request") if has_id else None
        if has_id and (
            isinstance(request_id, bool)
            or not isinstance(request_id, (str, int))
        ):
            return self._error(None, -32600, "Invalid Request")

        params = message.get("params", {})
        if not isinstance(params, dict):
            return self._error(request_id, -32602, "Invalid params") if has_id else None

        if method == "initialize":
            if not has_id:
                return None
            requested = params.get("protocolVersion")
            if not isinstance(requested, str):
                return self._error(request_id, -32602, "protocolVersion is required")
            version = requested if requested in SUPPORTED_PROTOCOLS else SERVER_PROTOCOL_VERSION
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "mcp-lab-gateway", "version": "0.1.0"},
                },
            }

        if method == "notifications/initialized":
            self._initialized = True
            return None

        if method.startswith("notifications/"):
            return None

        if not has_id:
            return None

        if method == "ping":
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}

        if not self._initialized:
            return self._error(request_id, -32002, "Server not initialized")

        if method == "tools/list":
            tools = list(self.gateway.list_tools(self.principal))
            cursor = params.get("cursor")
            offset = 0
            if cursor is not None:
                if not isinstance(cursor, str) or not cursor.isdigit():
                    return self._error(request_id, -32602, "cursor must be a non-negative integer string")
                offset = int(cursor)
                if offset > len(tools):
                    return self._error(request_id, -32602, "cursor is outside the tool catalogue")
            page_size = 100
            page = tools[offset:offset + page_size]
            result = {"tools": page}
            if offset + page_size < len(tools):
                result["nextCursor"] = str(offset + page_size)
            return {"jsonrpc": "2.0", "id": request_id, "result": result}

        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(name, str) or not isinstance(arguments, dict):
                return self._error(request_id, -32602, "tools/call requires name and object arguments")
            try:
                result = self.gateway.call_tool(self.principal, name, arguments)
            except GatewayError as exc:
                result = self._tool_error(str(exc))
            return {"jsonrpc": "2.0", "id": request_id, "result": result}

        return self._error(request_id, -32601, "Method not found")

    def serve(self) -> int:
        while True:
            raw = self.input_stream.readline(MAX_MESSAGE_BYTES + 1)
            if raw == "":
                return 0
            if len(raw.encode("utf-8")) > MAX_MESSAGE_BYTES or not raw.endswith("\n"):
                self.error_stream.write("[mcp-lab] oversized or unterminated stdio message\n")
                self.error_stream.flush()
                return 2
            try:
                message = json.loads(raw, parse_constant=_parse_constant)
            except (json.JSONDecodeError, ValueError):
                response = self._error(None, -32700, "Parse error")
            else:
                response = self.handle_message(message)
            if response is not None:
                try:
                    encoded = json.dumps(response, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                except (TypeError, ValueError):
                    encoded = json.dumps(self._error(None, -32603, "Internal error"), separators=(",", ":"))
                self.output_stream.write(encoded + "\n")
                self.output_stream.flush()
