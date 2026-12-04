#!/usr/bin/env python3
"""Synthetic public-API compatibility probe for MCP Python SDK 2.3.0.

This is test-only. It does not import the private Home Lab runtime or change the
product dependency pin. It verifies the proposed two-server grouped-tool facade.
"""

from __future__ import annotations

import asyncio
import json
import queue
import subprocess
import sys
import threading
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult
from starlette.testclient import TestClient


DISCOVER_REQUEST = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "server/discover",
    "params": {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    },
}

LEGACY_PROBE_REQUEST = {
    "jsonrpc": "2.0",
    "id": "openai-mcp-discover",
    "method": "server/discover",
    "params": {},
}

INITIALIZED_NOTIFICATION = {
    "jsonrpc": "2.0",
    "method": "notifications/initialized",
    "params": {},
}

TOOLS_LIST_REQUEST = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/list",
    "params": {},
}


LEGACY_INITIALIZE_REQUEST = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "mcp-lab-sdk-v2-poc", "version": "0.0.1"},
    },
}


def build_servers() -> tuple[MCPServer, MCPServer]:
    """Build an internal registry and a public grouped facade."""
    registry = MCPServer("mcp-lab-internal-registry")
    public = MCPServer("mcp-lab-public-facade")

    @registry.tool()
    def echo(message: str) -> str:
        return f"echo:{message}"

    @registry.tool()
    async def async_echo(message: str) -> str:
        return f"async:{message}"

    async def dispatch(
        operation: Literal["echo", "async_echo"],
        arguments: dict[str, Any],
    ) -> CallToolResult:
        # The internal server validates and executes the original tool. It is
        # never exposed as a transport, so original names cannot be called by
        # an MCP client.
        return await registry.call_tool(operation, arguments)

    public.add_tool(
        dispatch,
        name="dispatch",
        description="Dispatch an operation through the private tool registry.",
        structured_output=False,
    )
    return registry, public


async def check_grouped_facade() -> None:
    registry, public = build_servers()

    internal_names = {tool.name for tool in await registry.list_tools()}
    public_names = {tool.name for tool in await public.list_tools()}
    assert internal_names == {"echo", "async_echo"}, internal_names
    assert public_names == {"dispatch"}, public_names

    sync_result = await public.call_tool(
        "dispatch",
        {"operation": "echo", "arguments": {"message": "hello"}},
    )
    assert not sync_result.is_error
    assert sync_result.content[0].text == "echo:hello"

    async_result = await public.call_tool(
        "dispatch",
        {"operation": "async_echo", "arguments": {"message": "world"}},
    )
    assert not async_result.is_error
    assert async_result.content[0].text == "async:world"

    # A raw tool name exists only on the unexposed registry server.
    try:
        direct_result = await public.call_tool("echo", {"message": "bypass"})
    except Exception:
        pass
    else:
        if not direct_result.is_error:
            raise AssertionError("Original tool was callable on the public server")

    # Original-tool schema validation must survive grouped dispatch.
    try:
        invalid_result = await public.call_tool(
            "dispatch",
            {"operation": "echo", "arguments": {"unexpected": "value"}},
        )
    except Exception:
        pass
    else:
        if not invalid_result.is_error:
            raise AssertionError("Invalid original-tool arguments were accepted")


async def _serve_stdio() -> None:
    _, public = build_servers()
    await public.run_stdio_async()


def _stdio_exchange(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    process = subprocess.Popen(
        [sys.executable, __file__, "--stdio-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert process.stdin is not None
    assert process.stdout is not None
    frames: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def read_frames() -> None:
        for line in process.stdout:
            line = line.strip()
            if line.startswith("{"):
                frames.put(json.loads(line))
        frames.put(None)

    reader = threading.Thread(target=read_frames, daemon=True)
    reader.start()
    responses: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    try:
        for request in requests:
            process.stdin.write(json.dumps(request) + "\\n")
            process.stdin.flush()
            if "id" not in request:
                continue
            expected_id = request["id"]
            while True:
                frame = frames.get(timeout=10)
                if frame is None:
                    raise AssertionError(
                        f"stdio stream ended before response to {request['method']}; "
                        f"received={responses + pending!r}"
                    )
                if frame.get("id") == expected_id:
                    responses.append(frame)
                    break
                pending.append(frame)

        process.stdin.close()
        process.wait(timeout=15)
        reader.join(timeout=5)
        stderr = process.stderr.read() if process.stderr is not None else ""
        if process.returncode != 0:
            raise AssertionError(
                f"stdio server exited {process.returncode}: {stderr}"
            )
        return responses + pending
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

def _stdio_request(request: dict[str, Any]) -> dict[str, Any]:
    frames = _stdio_exchange([request])
    response = next((frame for frame in frames if frame.get("id") == request["id"]), None)
    if response is None:
        raise AssertionError(f"stdio response missing for {request['method']}: {frames!r}")
    if "error" in response:
        raise AssertionError(f"stdio request {request['method']} failed: {response['error']}")
    return response["result"]


def check_stdio_protocols() -> None:
    discovered = _stdio_request(DISCOVER_REQUEST)
    assert "2026-07-28" in json.dumps(discovered), discovered

    # The control-plane sends a bare discovery probe before legacy initialize.
    # It must receive METHOD_NOT_FOUND without terminating the stdio connection.
    frames = _stdio_exchange(
        [
            LEGACY_PROBE_REQUEST,
            LEGACY_INITIALIZE_REQUEST,
            INITIALIZED_NOTIFICATION,
            TOOLS_LIST_REQUEST,
        ]
    )
    probe = next(
        (frame for frame in frames if frame.get("id") == "openai-mcp-discover"),
        None,
    )
    assert probe is not None, frames
    assert probe.get("error", {}).get("code") == -32601, probe
    assert probe.get("error", {}).get("message") == "Method not found", probe

    initialized = next((frame for frame in frames if frame.get("id") == 1), None)
    assert initialized is not None and "result" in initialized, frames
    assert (
        "protocolVersion" in initialized["result"]
        or "protocol_version" in initialized["result"]
    ), initialized

    tools = next((frame for frame in frames if frame.get("id") == 2), None)
    assert tools is not None and "result" in tools, frames
    tool_names = {tool["name"] for tool in tools["result"]["tools"]}
    assert tool_names == {"dispatch"}, tool_names

def check_streamable_http() -> None:
    _, public = build_servers()
    # Keep the SDK's default DNS-rebinding protection: its local allowlist
    # accepts localhost with an explicit port, not Starlette's "testserver".
    app = public.streamable_http_app(json_response=True, stateless_http=True)
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "server/discover",
    }
    with TestClient(app, base_url="http://localhost:8000") as client:
        response = client.post("/mcp", json=DISCOVER_REQUEST, headers=headers)
        rejected = client.post(
            "/mcp",
            json=DISCOVER_REQUEST,
            headers={**headers, "Host": "example.invalid:8000"},
        )
    if response.status_code != 200:
        raise AssertionError(
            f"Streamable HTTP discover failed: {response.status_code} {response.text}"
        )
    payload = response.json()
    assert "2026-07-28" in json.dumps(payload.get("result", {})), payload
    if rejected.status_code != 421 or rejected.text != "Invalid Host header":
        raise AssertionError(
            "Streamable HTTP accepted a disallowed Host header: "
            f"{rejected.status_code} {rejected.text}"
        )


def main() -> None:
    asyncio.run(check_grouped_facade())
    print("PASS: public two-server grouped facade, sync/async dispatch, validation and no bypass")
    check_stdio_protocols()
    print("PASS: server/discover and legacy initialize over stdio")
    check_streamable_http()
    print("PASS: server/discover over Streamable HTTP")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--stdio-server":
        asyncio.run(_serve_stdio())
    else:
        main()
