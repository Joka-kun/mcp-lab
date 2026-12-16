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
from mcp_lab.state import StateBusy, private_state_dir, resolve_workspace

_MAX_FILE_BYTES = 256 * 1024
_MAX_STATUS_ENTRIES = 500
_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_PROTECTED_DIRS = {
    ".git", ".beads", ".state", ".mcp-lab", ".ssh", ".aws", ".azure", ".kube",
    "credentials", "secrets",
}
_SECRET_NAMES = {
    ".env", ".envrc", ".npmrc", ".pypirc", ".netrc", ".git-credentials",
    "credentials.json", "secrets.json", "id_rsa", "id_ed25519", "known_hosts",
}
_SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".kubeconfig", ".token"}


class WorkspaceFileError(RuntimeError):
    """A workspace read/status refusal with a caller-safe message."""


class _GitOutputLimit(WorkspaceFileError):
    """The command exceeded its bounded capture; only callers with safe fallback handle it."""


def _git(root: Path, *arguments: str, max_output: int = 65_536) -> str:
    executable = shutil.which("git", path=os.defpath)
    if executable is None:
        raise WorkspaceFileError("Git is required for workspace inspection")
    trusted = ("-c", f"safe.directory={root}") if catalog_git_paths(root) else ()
    try:
        result = run_bounded_process(
            [executable, "--no-optional-locks", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *trusted, *arguments],
            cwd=root,
            environment=git_environment(private_state_dir()),
            timeout_seconds=30,
            max_total_output_bytes=max_output,
            stdout_errors="strict",
        )
    except StateBusy:
        raise
    except UnicodeDecodeError:
        raise WorkspaceFileError("Git output is not valid UTF-8 text") from None
    except (OSError, RuntimeError) as exc:
        if isinstance(exc, ProcessRunnerError):
            if exc.kind == "output_limit":
                raise _GitOutputLimit("Git inspection exceeded its output limit") from None
            if exc.kind == "timeout":
                raise WorkspaceFileError("Git inspection timed out; retry or check workspace access") from None
    else:
        if result.returncode == 0:
            return result.stdout
    # Native errors can contain private paths or configuration. Only fixed
    # messages cross the MCP boundary, even when inspecting metadata.
    raise WorkspaceFileError("Git inspection failed; check the registered repository and its HEAD")


def _workspace(workspace_id: str, include_branch: bool = False) -> tuple[Any, Path, str, str | None]:
    try:
        workspace, root = resolve_workspace(workspace_id, allow_name=True)
    except (OSError, ValueError) as exc:
        raise WorkspaceFileError("unknown or unavailable registered workspace") from exc
    arguments = ("rev-parse", "--show-toplevel", "HEAD")
    if include_branch:
        arguments += ("--abbrev-ref", "HEAD")
    fields = _git(root, *arguments).removesuffix(chr(10)).rsplit(chr(10), 2 if include_branch else 1)
    if len(fields) != (3 if include_branch else 2):
        raise WorkspaceFileError("Git did not return a valid workspace and HEAD identity")
    top, head = fields[:2]
    if Path(top) != root:
        raise WorkspaceFileError("registered workspace is not the Git repository root")
    if not _SHA.fullmatch(head):
        raise WorkspaceFileError("Git did not return a valid HEAD object ID")
    branch = fields[2] if include_branch and fields[2] != "HEAD" else None
    return workspace, root, head, branch


def _safe_relative_path(value: str) -> tuple[str, ...]:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise WorkspaceFileError("path must be a non-empty relative path of at most 1024 characters")
    if "\x00" in value or "\\" in value or any(ord(char) < 32 for char in value):
        raise WorkspaceFileError("path contains unsupported characters")
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise WorkspaceFileError("path must stay inside the selected workspace")
    for part in path.parts:
        normalized = part.casefold()
        if normalized in _PROTECTED_DIRS or normalized.startswith(".beads.migrated-"):
            raise WorkspaceFileError("workspace metadata, control and credential directories are not readable")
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
    return content.encode("utf-8")


def _status_listing(root: Path) -> tuple[str, str]:
    # Only output overflow justifies reduced detail. Do not mask Git errors,
    # missing repositories, timeouts, or permission failures.
    for mode, detail in (("all", "all"), ("normal", "collapsed-untracked"),
                         ("no", "tracked-only")):
        try:
            return _git(root, "status", "--porcelain=v1", "-z",
                        f"--untracked-files={mode}", max_output=65_536), detail
        except _GitOutputLimit:
            continue
    return "", "omitted"


def _diff_stat(root: Path, *flags: str) -> tuple[str, bool]:
    args = ("diff", *flags, "--no-ext-diff", "--no-textconv")
    try:
        return _git(root, *args, "--stat", "--", max_output=16_384), False
    except _GitOutputLimit:
        try:
            return _git(root, *args, "--stat-width=100", "--stat-count=64",
                        "--", max_output=16_384), True
        except _GitOutputLimit:
            return "[diff stat omitted: output limit exceeded]", True


def git_status(workspace_id: str, *, include_diff_stats: bool = True) -> dict[str, Any]:
    """Return bounded Git state; summary callers can omit diff counts, not freshness checks."""
    workspace, root, head, branch = _workspace(workspace_id, include_branch=True)
    raw, detail = _status_listing(root)
    entries = raw.split("\0")
    changes: list[dict[str, Any]] = []
    index = 0
    truncated = detail != "all"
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
    unstaged_stat, staged_stat = "", ""
    unstaged_truncated = staged_truncated = False
    if include_diff_stats:
        if truncated or any(change["unstaged"] for change in changes):
            unstaged_stat, unstaged_truncated = _diff_stat(root)
        if truncated or any(change["staged"] for change in changes):
            staged_stat, staged_truncated = _diff_stat(root, "--cached")
    if _git(root, "rev-parse", "HEAD").strip() != head:
        raise WorkspaceFileError("Git HEAD changed while status was being collected")
    return {
        "workspace_id": workspace.id,
        "head_sha": head,
        "branch": branch,
        "clean": not changes and not truncated,
        "changed_files": changes,
        "truncated": truncated,
        "status_detail": detail,
        "unstaged_diff_stat": unstaged_stat,
        "staged_diff_stat": staged_stat,
        "unstaged_diff_stat_truncated": unstaged_truncated,
        "staged_diff_stat_truncated": staged_truncated,
    }


def read_file(workspace_id: str, path: str, revision: str = "head") -> dict[str, Any]:
    """Read one bounded UTF-8 regular file from HEAD or the safe current worktree."""
    parts = _safe_relative_path(path)
    if revision not in {"head", "worktree"}:
        raise WorkspaceFileError("revision must be head or worktree")
    workspace, root, head, _ = _workspace(workspace_id)
    if revision == "head":
        data = _head_blob(root, path, head)
        source = "head"
    else:
        pathspec = f":(literal){path}"
        listing = _git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", pathspec, max_output=16_384)
        if path not in listing.split(chr(0)):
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


def entry_points(workspace_id: str, expected_head: str) -> list[str]:
    """Only regular files from this commit. No directory walk or file bodies."""
    _, root, head, _ = _workspace(workspace_id)
    if head != expected_head:
        raise WorkspaceFileError("Git HEAD changed during orientation, refresh the workspace")
    names = (
        "AGENTS.md", "README.md", "ROADMAP.md", "CONTRIBUTING.md", "docs/architecture.md",
        "docs/mcp-workflow.md", "pyproject.toml", "requirements.txt", "package.json",
        "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "build.gradle.kts", "Gemfile",
        "composer.json", "Makefile", "compose.yaml", "Dockerfile",
    )
    listing = _git(root, "ls-tree", "-z", head, "--", *names)
    files = {row.partition("\t")[2] for row in listing.split("\0")
             if row.startswith(("100644 blob ", "100755 blob "))}
    return [name for name in names if name in files]
