"""Small deterministic MCP stdio backend used only by contract tests."""
from __future__ import annotations

import json
import os
import sys


def send(message):
    sys.stdout.write(json.dumps(message, separators=(",", ":"), allow_nan=False) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    try:
        request = json.loads(line)
    except json.JSONDecodeError:
        continue
    if not isinstance(request, dict):
        continue
    method = request.get("method")
    request_id = request.get("id")
    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": request.get("params", {}).get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "fake-backend", "version": "1.0.0"}
            }
        })
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        if "--oversized" in sys.argv:
            sys.stdout.write(
                '{"jsonrpc":"2.0","id":%s,"result":{"tools":[]}}%s\n'
                % (json.dumps(request_id), " " * (4 * 1024 * 1024))
            )
            sys.stdout.flush()
            continue
        send({
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "tools": [
                    {"name": "health", "description": "Health", "inputSchema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
                    {"name": "echo", "description": "Echo", "inputSchema": {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"], "additionalProperties": False}},
                    {"name": "inspect_env", "description": "Inspect safe environment forwarding", "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
                    {"name": "slow", "description": "Slow test tool", "inputSchema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}
                ]
            }
        })
    elif method == "tools/call":
        params = request.get("params", {})
        name = params.get("name")
        if name == "health":
            value = "ok"
        elif name == "echo":
            value = params.get("arguments", {}).get("message", "")
        elif name == "inspect_env":
            value = json.dumps({
                "runtime_key_present": "CONTROL_PLANE_API_KEY" in os.environ,
                "safe_value": os.environ.get("MCP_LAB_TEST_SAFE_VALUE", "")
            })
        elif name == "slow":
            import time
            time.sleep(2)
            value = "late"
        else:
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": "unknown tool"}
            })
            continue
        send({
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"content": [{"type": "text", "text": value}]}
        })
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": request_id, "result": {}})
