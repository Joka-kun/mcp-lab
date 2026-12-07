"""Explicit connections to local Git roots and optional GitHub repositories."""
from __future__ import annotations

import re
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
    "repository": ("id", "full_name", "description", "private", "default_branch", "html_url", "archived"),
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


def attach_project(
    name: str, *, path: Path | None, repository: str | None, remote: str | None,
) -> Project:
    name, _ = _validate_name(name)
    if path is None and repository is None:
        raise ValueError("provide a local path, a GitHub repository, or both")
    if remote is not None and (path is None or repository is None):
        raise ValueError("--remote requires both --path and --repo")
    repository = repository_name(repository) if repository is not None else None
    root = _canonical_workspace_path(path) if path is not None else None
    remote = (remote or "origin") if root is not None and repository is not None else None
    if root is not None:
        try:
            toplevel = Path(_git(root, private_state_dir(), "rev-parse", "--show-toplevel"))
        except RuntimeError as exc:
            # Only the genuine "not a repository" report becomes guidance;
            # other Git failures (timeouts, permissions) propagate with
            # their own message instead of a misleading project statement.
            if "not a git repository" not in str(exc):
                raise
            raise ValueError(
                "every MCP Lab project must be a Git repository; this directory is not "
                "one. Initialize it explicitly (for example, git init) or attach an "
                "existing repository root"
            ) from None
        if toplevel != root:
            raise ValueError("attach the Git repository root")
        if remote is not None:
            _validate_remote(root, repository, remote)

    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        workspace_id = None
        if root is not None:
            existing_workspace = connection.execute(
                "SELECT id FROM workspaces WHERE root_path = ?", (str(root),),
            ).fetchone()
            workspace_id = existing_workspace["id"] if existing_workspace else _register_workspace(connection, name, str(root)).id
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
        data = _github(
            executable, Path(temporary), _github_environment(executable),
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
