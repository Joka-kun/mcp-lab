"""Operator CLI for MCP Lab."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from mcp_lab_gateway.backend_client import BackendClientError, StdioBackendClient
from mcp_lab_gateway.gateway import MCPGateway
from mcp_lab_gateway.server import MCPStdioServer
from mcp_lab_contracts import BackendTransport
from .config import ConfigError, load_platform_config

DEFAULT_CONFIG = Path.home() / ".config" / "mcp-lab" / "config.json"


def _cli_script_path() -> str:
    candidate = Path(__file__).resolve().parents[4] / "bin" / "mcp-lab"
    if candidate.is_file():
        return str(candidate)
    return str(Path(sys.argv[0]).resolve())


def _add_config_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="MCP Lab config JSON")


def _run_stdio_gateway(config_path: Path, principal_name: str) -> int:
    config = load_platform_config(config_path)
    principal = config.principals.get(principal_name)
    if principal is None:
        raise ConfigError(f"principal is not configured: {principal_name}")

    clients: dict[str, StdioBackendClient] = {}
    try:
        for backend in config.registry.backends():
            if backend.transport is not BackendTransport.STDIO:
                raise ConfigError(
                    f"backend {backend.id} uses Streamable HTTP, whose client adapter is not yet implemented"
                )
            clients[backend.id] = StdioBackendClient(backend)
        gateway = MCPGateway(config.registry, clients)
        return MCPStdioServer(gateway, principal).serve()
    finally:
        for client in clients.values():
            client.close()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mcp-lab", description="MCP Lab operator and local-agent CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    config_cmd = sub.add_parser("config", help="inspect and validate platform configuration")
    config_sub = config_cmd.add_subparsers(dest="config_action", required=True)
    config_validate = config_sub.add_parser("validate", help="validate configuration and route registry")
    _add_config_argument(config_validate)

    gateway_cmd = sub.add_parser("gateway", help="run the stable MCP gateway")
    gateway_sub = gateway_cmd.add_subparsers(dest="gateway_transport", required=True)
    gateway_stdio = gateway_sub.add_parser("stdio", help="serve MCP over stdio")
    _add_config_argument(gateway_stdio)
    gateway_stdio.add_argument("--principal", default="openai-tunnel")

    agent_cmd = sub.add_parser("agent", help="local agent integration")
    agent_sub = agent_cmd.add_subparsers(dest="agent_action", required=True)
    agent_serve = agent_sub.add_parser("serve", help="serve MCP tools to a local agent")
    agent_serve.add_argument("--transport", choices=["stdio"], default="stdio")
    _add_config_argument(agent_serve)
    agent_serve.add_argument("--principal", default="local-agent")

    agent_config = agent_sub.add_parser("config", help="print a generic MCP client configuration")
    agent_config.add_argument("--transport", choices=["stdio"], default="stdio")
    agent_config.add_argument("--principal", default="local-agent")
    _add_config_argument(agent_config)
    agent_config.add_argument("--format", choices=["json"], default="json")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "config" and args.config_action == "validate":
            config = load_platform_config(args.config)
            print(
                "CONFIG PASS "
                f"profile={config.tunnel_profile} tunnel_id={config.tunnel_id} "
                f"backends={len(config.registry.backends())} routes={len(config.registry)} "
                f"principals={','.join(sorted(config.principals))}"
            )
            return 0

        if args.command == "gateway" and args.gateway_transport == "stdio":
            return _run_stdio_gateway(args.config, args.principal)

        if args.command == "agent" and args.agent_action == "serve":
            return _run_stdio_gateway(args.config, args.principal)

        if args.command == "agent" and args.agent_action == "config":
            command = {
                "command": sys.executable,
                "args": [
                    _cli_script_path(),
                    "agent",
                    "serve",
                    "--transport",
                    args.transport,
                    "--config",
                    str(args.config.expanduser().resolve()),
                    "--principal",
                    args.principal,
                ],
            }
            print(json.dumps({"mcpServers": {"mcp-lab": command}}, indent=2))
            return 0

        return 2
    except (ConfigError, BackendClientError, ValueError, OSError) as exc:
        print(f"mcp-lab: {exc}", file=sys.stderr)
        return 1
