"""Choose an OpenSpec home by registered identity, never from caller paths."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import stat
import uuid

from mcp_lab.git import run_git
from mcp_lab.state import _database, default_state_dir, private_state_dir


class StorageError(ValueError):
    def __init__(self, status: str):
        super().__init__(f"OpenSpec storage is {status}")
        self.status = status


def _directory(path: Path, *, private: bool = False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except PermissionError as exc:
        raise StorageError("permission_denied") from exc
    except OSError as exc:
        raise StorageError("unavailable") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise StorageError("unsafe")
    if private and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise StorageError("unsafe")
    return True


def select(workspace_id: str, source: Path) -> Path | None:
    """Return local, private, or absent. Never provision or silently change authority."""
    local = _directory(source / "openspec")
    try:
        if str(uuid.UUID(workspace_id)) != workspace_id:
            raise ValueError
    except ValueError:
        if local:
            return source
        raise StorageError("unsafe") from None
    state = default_state_dir()
    parent = state / "specs"
    external = parent / workspace_id
    with _database() as db:
        binding = db.execute(
            "SELECT private_specs FROM workspace_bindings WHERE workspace_id=?", (workspace_id,)
        ).fetchone()
    bound = bool(binding and binding["private_specs"])
    exists = (_directory(state, private=True) and _directory(parent, private=True)
              and _directory(external, private=True))
    if local and (exists or bound):
        raise StorageError("conflict")
    if local:
        return source
    if state.resolve().is_relative_to(source):
        raise StorageError("unsafe")
    if bound != exists:
        raise StorageError("incomplete")
    if not exists:
        return None
    for directory in (external / ".git", external / "openspec", external / "openspec" / "changes",
                      external / "openspec" / "specs"):
        if not _directory(directory):
            raise StorageError("incomplete")
    return external


def scaffold(root: Path) -> None:
    """Create the OpenSpec folders; an existing tree is left as it is."""
    for folder in ("changes", "specs"):
        (root / "openspec" / folder).mkdir(parents=True, mode=0o700, exist_ok=True)


def snapshot(root: Path, *, initialize: bool = False) -> str:
    """Record only the managed OpenSpec tree in its independent local Git history."""
    def git(*args: str) -> str:
        return run_git(root, private_state_dir(), "-c", "user.name=MCP Lab",
                       "-c", "user.email=specs@localhost", "-c", "commit.gpgSign=false",
                       "-c", "gc.auto=0", *args, environment={"GIT_CONFIG_GLOBAL": os.devnull})

    if initialize:
        git("init", "--quiet", "--template=", "-b", "main")
    git("add", "--force", "--all", "--", "openspec")
    tree = git("write-tree")
    if initialize or git("rev-parse", "HEAD^{tree}") != tree:
        git("commit", "--quiet", "-m", "Record OpenSpec revision")
    return git("rev-parse", "HEAD")


def verify_history(root: Path, home: Path) -> str:
    """Verify both the committed history and the files actually used by OpenSpec."""
    def git(*args: str) -> str:
        return run_git(root, home, "--no-optional-locks", "--no-replace-objects", *args,
                       environment={"GIT_CONFIG_GLOBAL": os.devnull}, exact_text=True)

    try:
        revision = git("rev-parse", "--verify", "HEAD^{commit}").strip()
        git("fsck", "--full", "--no-dangling")
        if git("status", "--porcelain", "--untracked-files=all", "--ignored", "--", "openspec"):
            raise ValueError("private OpenSpec files differ from committed history")
        return revision
    except (OSError, RuntimeError) as exc:
        raise ValueError("private OpenSpec Git history failed verification") from exc


def publish(workspace_id: str, source: Path, stage: Path) -> Path:
    parent = private_state_dir() / "specs"
    parent.mkdir(mode=0o700, exist_ok=True)
    if select(workspace_id, source) is not None:
        raise StorageError("conflict")
    target = parent / workspace_id
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO workspace_bindings (workspace_id, private_specs) VALUES (?, 1)
               ON CONFLICT(workspace_id) DO UPDATE SET private_specs=1""", (workspace_id,),
        )
        stage.rename(target)
        try:
            db.commit()
        except sqlite3.Error:
            # Return the unpublished tree to the caller's staging area. A
            # stranded target would conflict with the restored local tree.
            target.rename(stage)
            raise
    return target
