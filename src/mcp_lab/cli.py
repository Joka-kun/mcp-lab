"""MCP Lab's installed local control CLI."""
from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from typing import Any

from mcp_lab import __version__
from mcp_lab.components import component_summaries
from mcp_lab.server import create_server, lab_status_snapshot


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _status(_args: argparse.Namespace) -> int:
    print(lab_status_snapshot().model_dump_json(indent=2))
    return 0


def _components_list(_args: argparse.Namespace) -> int:
    _print_json(component_summaries())
    return 0


def _server_run(_args: argparse.Namespace) -> int:
    create_server().run(transport="stdio")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp-lab",
        description="Inspect and run the local MCP Lab Core.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"mcp-lab {__version__}",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    status = commands.add_parser("status", help="print the verified Core and Developer profile status")
    status.set_defaults(handler=_status)

    components = commands.add_parser("components", help="inspect upstream Developer components")
    component_commands = components.add_subparsers(dest="components_command", required=True)
    component_list = component_commands.add_parser("list", help="list component versions and qualification")
    component_list.set_defaults(handler=_components_list)

    server = commands.add_parser("server", help="run the MCP server")
    server_commands = server.add_subparsers(dest="server_command", required=True)
    server_run = server_commands.add_parser("run", help="run the canonical MCP server over stdio")
    server_run.set_defaults(handler=_server_run)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
