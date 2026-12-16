"""Small-catalog timing control. Not a replacement for the canonical Python server."""

import os
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from mcp_lab import superpowers
from mcp_lab.projects import _project
from mcp_lab.server import LocalProjectCandidate, ProjectInfo, WorkspaceInfo, WorkspaceUnregisterPreviewInfo, _workspace_info
from mcp_lab.state import _from_row, _workspace_unregister_preview

server = MCPServer("MCP Lab isolated timing control")


@contextmanager
def snapshot_db():
    snapshot = Path(os.environ["MCP_LAB_SPIKE_DIR"]) / "workspace-snapshot.sqlite3"
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA user_version").fetchone()[0] != 10:
            raise ValueError("unsupported schema")
        yield db


@server.tool()
def workspace_list() -> list[WorkspaceInfo]:
    """List explicitly registered MCP Lab workspaces; this does not scan the host."""
    with snapshot_db() as db:
        rows = db.execute(
            "SELECT id, name, root_path, created_at FROM workspaces ORDER BY name_key, root_path"
        )
        return [_workspace_info(_from_row(row)) for row in rows]


@server.tool()
def workspace_unregister_preview(workspace_id: str) -> WorkspaceUnregisterPreviewInfo:
    """Preview workspace dependencies; this never changes registry or filesystem state."""
    if not workspace_id.strip():
        raise ValueError("workspace ID must be a non-empty string")
    with snapshot_db() as db:
        row = db.execute("SELECT id, name, root_path FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
        if row is None:
            return WorkspaceUnregisterPreviewInfo(id=workspace_id, found=False)
        return WorkspaceUnregisterPreviewInfo(**asdict(_workspace_unregister_preview(db, row)))


@server.tool()
def workspace_migration_status(workspace_id: str) -> dict[str, Any]:
    """Show the recorded migration receipt; this never changes state."""
    from mcp_lab.store_migration import receipt

    return receipt(workspace_id) or {"status": "not migrated", "workspace_id": workspace_id}


@server.tool()
def project_list() -> list[ProjectInfo]:
    """List saved project attachments from the existing registry; no filesystem scan or network access."""
    with snapshot_db() as db:
        rows = db.execute(
            "SELECT p.id, p.name, p.workspace_id, w.root_path AS path, p.repository, p.remote "
            "FROM projects AS p LEFT JOIN workspaces AS w ON w.id = p.workspace_id "
            "ORDER BY p.name COLLATE NOCASE, p.id"
        )
        return [ProjectInfo(**asdict(_project(row))) for row in rows]


@server.tool()
def project_discover(query: str = "") -> list[LocalProjectCandidate]:
    """Find verified Git roots within the configured project catalog, optionally by name."""
    from mcp_lab.projects import discover_local_projects

    return [LocalProjectCandidate(**item) for item in discover_local_projects(query)]


@server.tool()
def project_attach(name: str, path: str) -> ProjectInfo:
    """Attach an explicitly selected existing absolute local Git root without cloning or modifying it."""
    from mcp_lab.projects import attach_project

    return ProjectInfo(**asdict(attach_project(
        name, path=Path(path), repository=None, remote=None, catalog_only=True,
    )))


@server.tool()
def openspec_list(workspace_id: str, item_type: str = "changes", sort: str = "recent") -> dict[str, Any]:
    """List native OpenSpec changes or specs in one registered workspace."""
    from mcp_lab.openspec import list_items

    if item_type not in {"changes", "specs"}:
        raise ValueError("item_type must be changes or specs")
    result = list_items(HERE.parents[1], workspace_id, specs=item_type == "specs", sort=sort)
    return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}


@server.tool()
def openspec_show(workspace_id: str, item_name: str, item_type: str | None = None) -> dict[str, Any]:
    """Show one native OpenSpec change or spec as bounded JSON."""
    from mcp_lab.openspec import show_item

    result = show_item(HERE.parents[1], workspace_id, item_name, item_type=item_type)
    return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}


@server.tool()
def openspec_read_artifact(
    workspace_id: str, change: str, artifact: str, capability: str | None = None,
) -> dict[str, Any]:
    """Read one allowlisted OpenSpec artifact with its SHA-256 revision."""
    from mcp_lab.openspec import read_artifact

    return read_artifact(workspace_id, change, artifact, capability=capability)


@server.tool()
def openspec_validate(workspace_id: str, change: str) -> dict[str, Any]:
    """Run pinned strict native OpenSpec validation without mutating the workspace."""
    from mcp_lab.openspec import validate_item

    result = validate_item(HERE.parents[1], workspace_id, change)
    return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}


def configure_package_fixture():
    # The canonical Python reader normally locates assets next to its module.
    # Repoint only this test process to the same disposable assets as Rust.
    superpowers.__file__ = str(Path(os.environ["MCP_LAB_SPIKE_DIR"]) / "superpowers.py")


@server.tool()
def developer_skills_list() -> dict[str, Any]:
    """List the pinned, integrity-checked Superpowers skills available to ChatGPT."""
    return superpowers.list_skills()


@server.tool()
def developer_skill_read(skill_id: str) -> dict[str, Any]:
    """Read one pinned Superpowers skill as inert UTF-8 instructions; no code is executed."""
    return superpowers.read_skill(skill_id)


if __name__ == "__main__":
    configure_package_fixture()
    server.run(transport="stdio")
