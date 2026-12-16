"""One-tool timing control. Not a replacement for the canonical Python server."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from mcp.server import MCPServer

from mcp_lab.server import WorkspaceInfo, _workspace_info
from mcp_lab.state import _from_row

server = MCPServer("MCP Lab one-tool timing control")


@server.tool()
def workspace_list() -> list[WorkspaceInfo]:
    """List explicitly registered MCP Lab workspaces; this does not scan the host."""
    snapshot = Path(os.environ["MCP_LAB_SPIKE_DIR"]) / "workspace-snapshot.sqlite3"
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA user_version").fetchone()[0] != 10:
            raise ValueError("unsupported schema")
        rows = db.execute(
            "SELECT id, name, root_path, created_at FROM workspaces ORDER BY name_key, root_path"
        )
        return [_workspace_info(_from_row(row)) for row in rows]


if __name__ == "__main__":
    server.run(transport="stdio")
