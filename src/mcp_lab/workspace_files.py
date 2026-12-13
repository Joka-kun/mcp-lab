"""Workspace-scoped, bounded Git status and source-file reads for MCP agents."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from pathlib import Path, PurePosixPath
from typing import Any

from mcp_lab._process import ProcessRunnerError, git_environment, run_bounded_process
from mcp_lab.projects import catalog_git_paths
from mcp_lab.state import private_state_dir, resolve_workspace

_MAX_FILE_BYTES = 256 * 1024
_MAX_STATUS_ENTRIES = 500
_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_PROTECTED_DIRS = {".git", ".beads", ".state", ".mcp-lab", ".ssh", ".aws", ".azure", ".kube"}
_SECRET_NAMES = {
    ".env", ".envrc", ".npmrc", ".pypirc", ".netrc", ".git-credentials",
    "credentials.json", "secrets.json", "id_rsa", "id_ed25519", "known_hosts",
}
_SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".kubeconfig", ".token"}


class WorkspaceFileError(RuntimeError):
    """A bounded workspace read/status operation was refused or failed."""


def _git(root: Path, *arguments: str, max_output: int = 65_536) -> str:
    executable = shutil.which("git", path=os.defpath)
    if executable is None:
        raise WorkspaceFileError("Git is required for workspace inspection")
    trusted = ("-c", f"safe.directory={root}") if catalog_git_paths(root) else ()
    try:
        result = run_bounded_process(
            [executable, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *trusted, *arguments],
            cwd=root,
            environment=git_environment(private_state_dir()),
            timeout_seconds=30,
            max_total_output_bytes=max_output,
        )
    except (OSError, RuntimeError) as exc:
        raise WorkspaceFileError(f"Git inspection failed: {exc}") from exc
    if result.returncode:
        raise WorkspaceFileError(f"Git {arguments[0]} failed: {result.stderr.strip()[:1000]}")
    return result.stdout


def _workspace(workspace_id: str) -> tuple[Any, Path]:
    try:
        workspace, root = resolve_workspace(workspace_id, allow_name=True)
    except (OSError, ValueError) as exc:
        raise WorkspaceFileError("unknown or unavailable registered workspace") from exc
    top = Path(_git(root, "rev-parse", "--show-toplevel").strip())
    if top != root:
        raise WorkspaceFileError("registered workspace is not the Git repository root")
    return workspace, root


def _safe_relative_path(value: str) -> tuple[str, ...]:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise WorkspaceFileError("path must be a non-empty relative path of at most 1024 characters")
    if "\x00" in value or "\\" in value or any(ord(char) < 32 for char in value):
        raise WorkspaceFileError("path contains unsupported characters")
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise WorkspaceFileError("path must stay inside the selected workspace")
    if any(part in _PROTECTED_DIRS for part in path.parts):
        raise WorkspaceFileError("workspace metadata and control directories are not readable")
    name = path.name.casefold()
    if name in _SECRET_NAMES or (name.startswith(".env.") and name not in {".env.example", ".env.sample", ".env.template"}):
        raise WorkspaceFileError("credential and environment files are not readable")
    if name in _SECRET_SUFFIXES or any(name.endswith(suffix) for suffix in _SECRET_SUFFIXES):
        raise WorkspaceFileError("credential and key files are not readable")
    return path.parts


def _read_worktree(root: Path, parts: tuple[str, ...]) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        current = os.open(root, flags)
    except OSError as exc:
        raise WorkspaceFileError("workspace root is not a real directory") from exc
    try:
        for part in parts[:-1]:
            try:
                next_fd = os.open(part, flags, dir_fd=current)
            except OSError as exc:
                raise WorkspaceFileError("file path contains a symlink or missing directory") from exc
            os.close(current)
            current = next_fd
        try:
            fd = os.open(
                parts[-1],
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
                dir_fd=current,
            )
        except OSError as exc:
            raise WorkspaceFileError("file is missing, a symlink or not readable") from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise WorkspaceFileError("only regular single-link files can be read")
            if info.st_size > _MAX_FILE_BYTES:
                raise WorkspaceFileError("file exceeds the 256 KiB read limit")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, min(64 * 1024, _MAX_FILE_BYTES + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > _MAX_FILE_BYTES:
                    raise WorkspaceFileError("file exceeds the 256 KiB read limit")
            after = os.fstat(fd)
            if (
                (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                or total != after.st_size
            ):
                raise WorkspaceFileError("file changed while it was being read")
            return b"".join(chunks)
        finally:
            os.close(fd)
    finally:
        os.close(current)


def _head_blob(root: Path, path: str, revision: str) -> bytes:
    pathspec = f":(literal){path}"
    listing = _git(root, "ls-tree", "-z", revision, "--", pathspec, max_output=16_384)
    if not listing:
        raise WorkspaceFileError("file does not exist in the current Git HEAD")
    record = listing.split("\0", 1)[0]
    try:
        metadata, listed_path = record.split("\t", 1)
        mode, kind, object_id = metadata.split(" ")
    except ValueError as exc:
        raise WorkspaceFileError("Git returned an invalid tree entry") from exc
    if listed_path != path or kind != "blob" or mode not in {"100644", "100755"} or not _SHA.fullmatch(object_id):
        raise WorkspaceFileError("only committed regular text files can be read from HEAD")
    content = _git(root, "cat-file", "blob", object_id, max_output=_MAX_FILE_BYTES + 1024)
    if "\ufffd" in content:
        raise WorkspaceFileError("file is not valid UTF-8 text")
    return content.encode("utf-8")


def _output_limited(error: WorkspaceFileError) -> bool:
    cause = error.__cause__
    return isinstance(cause, ProcessRunnerError) and cause.kind == "output_limit"


def _status_output(root: Path) -> tuple[str, str]:
    # Keep the byte budget. Git can collapse a large untracked subtree without
    # changing the staged/unstaged state of tracked files.
    for mode, detail in (("all", "full"), ("normal", "collapsed_untracked")):
        try:
            return _git(root, "status", "--porcelain=v1", "-z",
                        f"--untracked-files={mode}", max_output=65_536), detail
        except WorkspaceFileError as exc:
            if not _output_limited(exc):
                raise
    # Both porcelain commands exceeded the output limit; never label this clean
    # or pretend that an empty file list is complete.
    return "", "summary_only"


def _diff_stat(root: Path, *, staged: bool) -> tuple[str, bool]:
    args = ("diff", "--no-ext-diff", "--no-textconv", *(("--cached",) if staged else ()))
    try:
        return _git(root, *args, "--stat", "--", max_output=16_384), False
    except WorkspaceFileError as exc:
        if not _output_limited(exc):
            raise
    return _git(root, *args, "--shortstat", "--", max_output=16_384), True


def git_status(workspace_id: str) -> dict[str, Any]:
    """Return bounded tracked/staged/unstaged/untracked state without file contents."""
    workspace, root = _workspace(workspace_id)
    identity = _git(root, "rev-parse", "HEAD", "--abbrev-ref", "HEAD").splitlines()
    if len(identity) != 2:
        raise WorkspaceFileError("Git did not return a valid HEAD and branch identity")
    head, branch_name = identity
    if not _SHA.fullmatch(head):
        raise WorkspaceFileError("Git did not return a valid HEAD object ID")
    branch = None if branch_name == "HEAD" else branch_name
    raw, status_detail = _status_output(root)
    entries = raw.split("\0")
    changes: list[dict[str, Any]] = []
    index = 0
    truncated = status_detail != "full"
    while index < len(entries) and entries[index]:
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            raise WorkspaceFileError("Git returned an invalid porcelain status entry")
        xy, path = entry[:2], entry[3:]
        if any(ord(char) < 32 for char in path):
            raise WorkspaceFileError("Git status contains a path with unsupported control characters")
        if "R" in xy or "C" in xy:
            index += 1  # -z emits the original path as the next NUL-delimited record
        changes.append({
            "path": path,
            "index_status": xy[0],
            "worktree_status": xy[1],
            "staged": xy[0] != " " and xy[0] != "?",
            "unstaged": xy[1] != " " and xy[1] != "?",
            "untracked": xy == "??",
        })
        if len(changes) >= _MAX_STATUS_ENTRIES:
            truncated = truncated or any(entries[index:])
            break
    unstaged_stat, unstaged_summary = _diff_stat(root, staged=False)
    staged_stat, staged_summary = _diff_stat(root, staged=True)
    if _git(root, "rev-parse", "HEAD").strip() != head:
        raise WorkspaceFileError("Git HEAD changed while status was being collected")
    return {
        "workspace_id": workspace.id,
        "head_sha": head,
        "branch": branch,
        "clean": not changes and status_detail == "full",
        "changed_files": changes,
        "truncated": truncated,
        "status_detail": status_detail,
        "unstaged_diff_stat": unstaged_stat,
        "staged_diff_stat": staged_stat,
        "unstaged_diff_stat_summary": unstaged_summary,
        "staged_diff_stat_summary": staged_summary,
    }


def read_file(workspace_id: str, path: str, revision: str = "head") -> dict[str, Any]:
    """Read one bounded UTF-8 regular file from HEAD or the safe current worktree."""
    parts = _safe_relative_path(path)
    if revision not in {"head", "worktree"}:
        raise WorkspaceFileError("revision must be head or worktree")
    workspace, root = _workspace(workspace_id)
    head = _git(root, "rev-parse", "HEAD").strip()
    if not _SHA.fullmatch(head):
        raise WorkspaceFileError("Git did not return a valid HEAD object ID")
    if revision == "head":
        data = _head_blob(root, path, head)
        source = "head"
    else:
        pathspec = f":(literal){path}"
        tracked = _git(root, "ls-files", "--stage", "--", pathspec, max_output=16_384)
        if not tracked:
            untracked = _git(root, "ls-files", "--others", "--exclude-standard", "--", pathspec, max_output=16_384)
            if not untracked:
                raise WorkspaceFileError("file is not tracked or visible as a non-ignored untracked file")
        data = _read_worktree(root, parts)
        source = "worktree"
    if _git(root, "rev-parse", "HEAD").strip() != head:
        raise WorkspaceFileError("Git HEAD changed while the file was being read")
    if len(data) > _MAX_FILE_BYTES or b"\x00" in data:
        raise WorkspaceFileError("file is binary or exceeds the 256 KiB text limit")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WorkspaceFileError("file is not UTF-8 text") from exc
    return {
        "workspace_id": workspace.id,
        "path": path,
        "source": source,
        "head_sha": head,
        "file_sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
        "content": content,
    }
