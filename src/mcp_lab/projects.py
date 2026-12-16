"""Explicit connections to local Git roots and optional GitHub repositories."""
from __future__ import annotations

import json
import os
import re
import stat
import shutil
import sqlite3
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp_lab.github import _github, _github_environment, repository_name
from mcp_lab.git import run_git as _git
from mcp_lab.state import (
    _canonical_workspace_path, _database, _register_workspace, _validate_name,
    private_state_dir, resolve_workspace,
)

_GITHUB_REMOTE = re.compile(r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)([^/]+/[^/]+)", re.I)
_SELECT = """
    SELECT projects.*, workspaces.root_path AS path
    FROM projects LEFT JOIN workspaces ON workspaces.id = projects.workspace_id
"""
_GITHUB_FIELDS = {
    "repository": ("id", "full_name", "description", "private", "default_branch", "html_url", "archived", "has_issues"),
    "issues": ("number", "title", "state", "html_url", "updated_at"),
    "pulls": ("number", "title", "state", "draft", "html_url", "updated_at"),
    "branches": ("name", "protected", "commit"),
    "commits": ("sha", "commit", "html_url"),
    "actions": ("id", "name", "status", "conclusion", "head_sha", "html_url", "updated_at"),
    "releases": ("id", "tag_name", "name", "draft", "prerelease", "html_url", "published_at"),
}
GITHUB_SECTIONS = tuple(_GITHUB_FIELDS)


@dataclass(frozen=True, slots=True)
class Project:
    id: str
    name: str
    mode: str
    workspace_id: str | None
    path: str | None
    repository: str | None
    remote: str | None


def _project(row: sqlite3.Row) -> Project:
    mode = "hybrid" if row["remote"] else ("github" if row["repository"] else "local")
    return Project(row["id"], row["name"], mode, row["workspace_id"], row["path"], row["repository"], row["remote"])


def _validate_remote(root: Path, repository: str, remote: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", remote):
        raise ValueError("invalid Git remote name")
    home = private_state_dir()
    try:
        urls = [
            _git(root, home, "remote", "get-url", *direction, "--all", remote)
            for direction in ((), ("--push",))
        ]
    except RuntimeError as exc:
        raise ValueError(f"could not resolve Git remote {remote}") from exc
    for url in "\n".join(urls).split("\n"):
        match = _GITHUB_REMOTE.fullmatch(url)
        if not match or repository_name(match[1].removesuffix(".git")) != repository:
            raise ValueError(f"Git remote {remote} does not match {repository}")


_MAX_CATALOG_ENTRIES = 1024


def _catalog_root() -> Path:
    configured = os.environ.get("MCP_LAB_PROJECTS_ROOT")
    if not configured:
        raise ValueError("no local project catalog configured")
    path = Path(configured)
    root = _canonical_workspace_path(path)
    if root != path:
        raise ValueError("project catalog must be an absolute canonical path")
    return root


def _catalog_contains(path: Path, catalog: Path) -> bool:
    if not path.is_relative_to(catalog):
        return False
    parts = path.relative_to(catalog).parts
    return 1 <= len(parts) <= 2 and all(not part.startswith(".") for part in parts)


def _is_catalog_git_root(path: Path) -> bool:
    try:
        return stat.S_ISDIR((path / ".git").lstat().st_mode)
    except OSError:
        return False


def catalog_git_paths(root: Path) -> tuple[Path, ...]:
    """Return exact Git ownership exceptions for a resolved catalog workspace."""
    configured = os.environ.get("MCP_LAB_PROJECTS_ROOT")
    if configured and _catalog_contains(root, Path(configured)):
        if _is_catalog_git_root(root):
            return root, root / ".git"
    return ()


def _verify_git_root(root: Path, *, trust_catalog_path: bool = False) -> None:
    options = ("-c", f"safe.directory={root}") if trust_catalog_path else ()
    try:
        toplevel = Path(_git(root, private_state_dir(), *options, "rev-parse", "--show-toplevel"))
    except RuntimeError as exc:
        if trust_catalog_path:
            raise ValueError("candidate Git root could not be verified") from exc
        if "not a git repository" not in str(exc):
            raise
        raise ValueError(
            "every MCP Lab project must be a Git repository; this directory is not "
            "one. Initialize it explicitly (for example, git init) or attach an "
            "existing repository root"
        ) from None
    if toplevel != root:
        raise ValueError("attach the Git repository root")


def _catalog_git_roots(catalog: Path) -> list[Path]:
    roots = []
    directories = [(catalog, 0)]
    visited = 0
    while directories:
        directory, depth = directories.pop()
        try:
            entries = os.scandir(directory)
        except PermissionError:
            if depth == 0:
                raise
            continue
        with entries:
            for entry in entries:
                visited += 1
                if visited > _MAX_CATALOG_ENTRIES:
                    raise ValueError("project catalog exceeds the discovery entry limit")
                if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                    continue
                path = Path(entry.path)
                try:
                    if path.resolve(strict=True) != path:
                        continue
                except OSError:
                    continue
                if not _is_catalog_git_root(path):
                    if depth == 0 and not os.path.lexists(path / ".git"):
                        directories.append((path, 1))
                    continue
                roots.append(path)
    return roots


def discover_local_projects(query: str = "") -> list[dict[str, str | None]]:
    """Find eligible local Git roots under the configured catalog on demand."""
    catalog = _catalog_root()
    if len(query) > 160:
        raise ValueError("project query must be at most 160 characters")
    query = query.strip().casefold()
    roots = _catalog_git_roots(catalog)
    with _database() as connection:
        rows = connection.execute(
            """SELECT w.root_path, p.id, p.name, p.workspace_id
               FROM workspaces w JOIN projects p ON p.workspace_id = w.id
               WHERE w.root_path IN (SELECT value FROM json_each(?))""",
            (json.dumps([str(path) for path in roots]),),
        )
        known = {row["root_path"]: row for row in rows}
    discovered = []
    for path in roots:
        relative = path.relative_to(catalog).as_posix()
        project = known.get(str(path))
        name = project["name"] if project else relative
        if query not in relative.casefold() and query not in name.casefold():
            continue
        try:
            # Recheck the candidate before trusting a Git root after the registry lookup.
            if path.resolve(strict=True) != path or not _is_catalog_git_root(path):
                continue
            _validate_name(name)
            _verify_git_root(path, trust_catalog_path=True)
        except (OSError, ValueError):
            continue
        discovered.append({
            "name": name, "path": str(path),
            "project_id": project["id"] if project else None,
            "workspace_id": project["workspace_id"] if project else None,
        })
    return sorted(discovered, key=lambda project: str(project["path"]))


def attach_project(
    name: str, *, path: Path | None, repository: str | None, remote: str | None,
    catalog_only: bool = False,
) -> Project:
    name, _ = _validate_name(name)
    if path is None and repository is None:
        raise ValueError("provide a local path, a GitHub repository, or both")
    if remote is not None and (path is None or repository is None):
        raise ValueError("--remote requires both --path and --repo")
    repository = repository_name(repository) if repository is not None else None
    if catalog_only and (path is None or repository is not None or not _catalog_contains(path, _catalog_root())):
        raise ValueError("attach an existing ordinary Git root within the configured project catalog")
    root = _canonical_workspace_path(path) if path is not None else None
    if catalog_only and (root is None or root != path or not _is_catalog_git_root(root)):
        raise ValueError("attach an existing ordinary Git root within the configured project catalog")
    remote = (remote or "origin") if root is not None and repository is not None else None
    if root is not None:
        _verify_git_root(root, trust_catalog_path=catalog_only)
        if remote is not None:
            _validate_remote(root, repository, remote)

    # Attaching a Git project already checks Git. Plain workspace registration
    # remains metadata-only. An unborn branch has no commit to record yet.
    anchor = None
    if root is not None:
        options = ("-c", f"safe.directory={root}") if catalog_only else ()
        head = _git(root, private_state_dir(), *options, "rev-parse", "--revs-only", "HEAD")
        if re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", head):
            anchor = head
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        workspace_id = None
        if root is not None:
            existing_workspace = connection.execute(
                "SELECT id FROM workspaces WHERE root_path = ?", (str(root),),
            ).fetchone()
            workspace_id = existing_workspace["id"] if existing_workspace else _register_workspace(connection, name, str(root)).id
        if anchor:
            connection.execute(
                """INSERT INTO workspace_bindings (workspace_id, git_anchor) VALUES (?, ?)
                   ON CONFLICT(workspace_id) DO UPDATE SET git_anchor = excluded.git_anchor
                   WHERE git_anchor IS NULL""", (workspace_id, anchor),
            )
        matches = connection.execute(
            _SELECT + " WHERE projects.repository = ? OR projects.workspace_id = ?", (repository, workspace_id),
        ).fetchall()
        if len(matches) > 1:
            raise ValueError("local and GitHub identities belong to different project records")
        if matches:
            previous = _project(matches[0])
            if (
                previous.name.casefold() != name.casefold()
                or (workspace_id and previous.workspace_id not in (None, workspace_id))
                or (repository and previous.repository not in (None, repository))
                or (remote and previous.remote not in (None, remote))
            ):
                raise ValueError("project attachment conflicts with an existing binding")
            project_id = previous.id
            connection.execute(
                """UPDATE projects SET workspace_id = COALESCE(workspace_id, ?),
                       repository = COALESCE(repository, ?), remote = COALESCE(remote, ?) WHERE id = ?""",
                (workspace_id, repository, remote, project_id),
            )
        else:
            project_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO projects (id, name, workspace_id, repository, remote) VALUES (?, ?, ?, ?, ?)",
                (project_id, name, workspace_id, repository, remote),
            )
        project = _project(connection.execute(_SELECT + " WHERE projects.id = ?", (project_id,)).fetchone())
        connection.commit()
        return project


def list_projects() -> list[Project]:
    with _database() as connection:
        return [_project(row) for row in connection.execute(_SELECT + " ORDER BY projects.name COLLATE NOCASE, projects.id")]


def projects_for_workspace(workspace_id: str) -> list[Project]:
    """Use the unique workspace binding without sorting the entire registry."""
    with _database() as connection:
        rows = connection.execute(_SELECT + " WHERE projects.workspace_id = ?", (workspace_id,))
        return [_project(row) for row in rows]


def get_project(project_id: str) -> Project:
    with _database() as connection:
        row = connection.execute(_SELECT + " WHERE projects.id = ?", (project_id,)).fetchone()
    if row is None:
        raise ValueError("unknown project ID")
    return _project(row)


def resolve_local_project(project_id: str) -> Project:
    project = get_project(project_id)
    if project.workspace_id is None:
        raise ValueError("this GitHub project needs a local checkout attached before starting a local workflow")
    _, root = resolve_workspace(project.workspace_id)
    if project.remote is not None:
        _validate_remote(root, project.repository, project.remote)
    return project


def inspect_github_project(project_id: str, section: str, *, limit: int = 20) -> Any:
    if not 1 <= limit <= 20:
        raise ValueError("--limit must be between 1 and 20")
    project = get_project(project_id)
    if project.repository is None:
        raise ValueError("this project has no GitHub connection")
    if section not in GITHUB_SECTIONS:
        raise ValueError("unknown GitHub inspection section")
    executable = shutil.which("gh")
    if executable is None:
        raise ValueError("GitHub inspection requires the gh CLI")
    executable = str(Path(executable).resolve())
    endpoint = f"repos/{project.repository}"
    if section != "repository":
        endpoint += "/actions/runs" if section == "actions" else f"/{section}"
    with tempfile.TemporaryDirectory(prefix="github-", dir=private_state_dir()) as temporary:
        environment = _github_environment(executable)
        if section == "issues":
            repository = _github(
                executable, Path(temporary), environment, "--method", "GET", f"repos/{project.repository}",
            )
            if not isinstance(repository, dict) or type(repository.get("has_issues")) is not bool:
                raise ValueError("GitHub repository did not report Issues availability")
            if not repository["has_issues"]:
                return {"status": "disabled", "issues": []}
        data = _github(
            executable, Path(temporary), environment,
            "--method", "GET", endpoint, *(("-f", f"per_page={limit}") if section != "repository" else ()),
        )
    if section == "repository":
        rows = [data]
    elif section == "actions" and isinstance(data, dict):
        rows = data.get("workflow_runs")
    else:
        rows = data
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("unexpected GitHub project response")
    public_rows = []
    for row in rows[:limit]:
        if section == "issues" and "pull_request" in row:
            continue
        selected = {field: row[field] for field in _GITHUB_FIELDS[section] if field in row}
        if section in {"branches", "commits"} and isinstance(selected.get("commit"), dict):
            fields = ("sha",) if section == "branches" else ("message",)
            selected["commit"] = {
                field: selected["commit"][field] for field in fields if field in selected["commit"]
            }
        public_rows.append(selected)
    return public_rows[0] if section == "repository" else public_rows
