"""MCP Lab project-local component bootstrap CLI."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from mcp_lab.artifacts import component_inventory, install_component

_BOOTSTRAP_COMPONENTS = ("beads", "openspec", "codebase-memory")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mcp-lab")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(os.environ.get("MCP_LAB_ROOT", Path.cwd())),
        help="MCP Lab project root (defaults to MCP_LAB_ROOT or the current directory)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    components = commands.add_parser("components", help="inspect or install upstream components")
    component_commands = components.add_subparsers(dest="component_action", required=True)
    component_commands.add_parser("list", help="show pinned components and local installation state")
    install = component_commands.add_parser("install", help="install one checksum-pinned candidate")
    install.add_argument("component", choices=_BOOTSTRAP_COMPONENTS)

    bootstrap = commands.add_parser(
        "bootstrap",
        help="install the verified-pinned native Developer Ecosystem binaries",
    )
    bootstrap.add_argument("--profile", choices=("developer",), default="developer")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    root = args.root.expanduser()
    manifest = root / "versions" / "components.lock.json"
    if not root.is_dir() or not manifest.is_file():
        print("mcp-lab: run from an MCP Lab checkout or pass --root to one", file=sys.stderr)
        return 2
    try:
        if args.command == "components" and args.component_action == "list":
            print(json.dumps(
                component_inventory(root, manifest_path=manifest),
                indent=2,
                sort_keys=True,
            ))
            return 0
        if args.command == "components" and args.component_action == "install":
            binary = install_component(root, args.component, manifest_path=manifest)
            print(f"Installed candidate: {args.component} -> {binary}")
            print("The candidate is not activated or qualified by installation alone.")
            return 0
        if args.command == "bootstrap":
            installed = []
            for component_id in _BOOTSTRAP_COMPONENTS:
                binary = install_component(root, component_id, manifest_path=manifest)
                installed.append({"component": component_id, "binary": str(binary)})
                print(f"Installed candidate: {component_id} -> {binary}")
            print("Superpowers remains agent-side and is not installed as a daemon.")
            print(json.dumps({"profile": args.profile, "installed": installed}, indent=2))
            print("Installation does not imply native qualification or activation.")
            return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"mcp-lab: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
