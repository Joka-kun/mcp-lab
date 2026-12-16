"""Isolated timing control backed by the canonical Python server catalog."""

import os
from pathlib import Path

from mcp_lab import superpowers
from mcp_lab.server import create_server

server = create_server()


def configure_package_fixture():
    # The canonical Python reader normally locates assets next to its module.
    # Repoint only this test process to the same disposable assets as Rust.
    superpowers.__file__ = str(Path(os.environ["MCP_LAB_SPIKE_DIR"]) / "superpowers.py")


if __name__ == "__main__":
    configure_package_fixture()
    server.run(transport="stdio")