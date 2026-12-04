"""Canonical MCP Lab Core server.

The first product slice deliberately exposes only read-only health and
capability-inventory tools. STDIO is the default transport.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from mcp.server.mcpserver import MCPServer

VERSION = "0.1.0"
SUPPORTED_PROFILES = frozenset({"core", "developer", "infrastructure", "full"})


def _selected_profile(profile: str | None) -> str:
    selected = profile if profile is not None else os.environ.get("MCP_LAB_PROFILE", "core")
    if selected not in SUPPORTED_PROFILES:
        allowed = ", ".join(sorted(SUPPORTED_PROFILES))
        raise ValueError(f"unsupported MCP Lab profile: {selected!r}; expected one of: {allowed}")
    return selected


def _json_text(payload: dict[str, object]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def create_server(profile: str | None = None) -> MCPServer:
    """Create the canonical server with the selected, validated product profile."""
    selected = _selected_profile(profile)
    server = MCPServer("mcp-lab")

    @server.tool()
    def health() -> str:
        """Return a minimal, secret-free MCP Lab health status."""
        return _json_text(
            {
                "product": "MCP Lab",
                "profile": selected,
                "status": "ok",
                "version": VERSION,
            }
        )

    @server.tool()
    def capabilities() -> str:
        """List only the read-only capabilities implemented by this Core build."""
        return _json_text(
            {
                "profile": selected,
                "capabilities": [
                    {"id": "core.capabilities", "read_only": True, "state": "ready"},
                    {"id": "core.health", "read_only": True, "state": "ready"},
                ],
            }
        )

    return server


async def _serve() -> None:
    await create_server().run_stdio_async()


def main() -> int:
    """Run MCP Lab Core over STDIO without writing diagnostics to stdout."""
    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError) as exc:
        print(f"MCP Lab Core: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
