"""Local-only project snapshots: recoverable points, file diff, apply, rollback.

These are the storage primitives for projects without Git (mission project
type A). A snapshot is a recoverable state point created before any change;
``diff_trees`` reports what changed at file level; ``mirror`` applies a work
area to the project or rolls the project back to a snapshot. No Git, remote,
commit or PR is required at any step.

The implemented copy strategy is ordinary copying — the verified mechanism
on the qualified ext4 verification host, where reflink is unavailable.
Reflink/CoW is a possible future optimization. Exclusions keep
caches, build artifacts and dependencies out of snapshots without excluding
project sources; size and file-count bounds avoid pointless full copies of
large projects.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

# Names and patterns never copied into a snapshot and never mirrored: caches,
# build artifacts, virtualenvs and dependency trees. Project sources are never
# excluded by default (an explicit policy may narrow this).
DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".git", "__pycache__", "*.pyc", "*.pyo", "*.pyd",
    ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "node_modules", ".venv", "venv", "env",
    "dist", "build", "*.egg-info", ".tox", ".nox",
    ".DS_Store", "Thumbs.db",
)
_MAX_DIFF_CHARS = 64 * 1024  # per-file content diff cap in diff_trees
_MAX_TEXT_BYTES = 64 * 1024
_MAX_TOTAL_DIFF_CHARS = 256 * 1024


class SnapshotError(ValueError):
    """A snapshot/diff/apply/rollback operation was refused."""


def _tree_root(value: str | Path, *, name: str, allow_missing: bool = False) -> Path:
    path = Path(value)
    if path.is_symlink():
        raise SnapshotError(f"{name} must not be a symbolic link")
    if not path.is_dir() and not (allow_missing and not path.exists()):
        raise SnapshotError(f"{name} must be an existing directory")
    return path.resolve()


def _separate_roots(source: Path, destination: Path) -> None:
    if source.is_relative_to(destination) or destination.is_relative_to(source):
        raise SnapshotError("source and destination must be disjoint trees")


def _walk_error(error: OSError) -> None:
    raise SnapshotError(f"cannot enumerate snapshot tree: {error}") from error


def _iter_files(root: Path, excludes: tuple[str, ...]) -> Iterator[Path]:
    """Enumerate regular files; unsupported managed entries fail closed.

    The caller must keep both trees quiescent. This static preflight is not
    protection against concurrent adversarial path replacement.
    """
    for dirpath, dirnames, filenames in os.walk(root, onerror=_walk_error):
        dirnames[:] = [d for d in dirnames if not _matches(d, excludes)]
        for name in dirnames:
            path = Path(dirpath) / name
            if not stat.S_ISDIR(path.lstat().st_mode):
                raise SnapshotError(f"unsupported directory entry: {path}")
        for name in filenames:
            if _matches(name, excludes):
                continue
            path = Path(dirpath) / name
            if not stat.S_ISREG(path.lstat().st_mode):
                raise SnapshotError(f"unsupported file entry: {path}")
            yield path


def _matches(name: str, patterns: tuple[str, ...]) -> bool:
    import fnmatch

    return any(fnmatch.fnmatch(name, pattern) for pattern in patterns)


def _relative(root: Path, path: Path) -> str:
    return str(path.relative_to(root))


@dataclass
class SnapshotInfo:
    root: Path
    files: int
    bytes: int
    method: str


def create_snapshot(
    source: str | Path,
    destination: str | Path,
    *,
    excludes: tuple[str, ...] = DEFAULT_EXCLUDES,
    max_bytes: int = 2 * 1024 * 1024 * 1024,
    max_files: int = 200_000,
) -> SnapshotInfo:
    """Copy *source* into a fresh recoverable *destination* snapshot.

    Excluded paths (caches, build artifacts, dependencies) are skipped. The
    total size and file count are bounded so a large project never produces an
    unbounded full copy; exceeding a bound is a typed refusal, not a silent
    partial snapshot. The destination must not already exist.
    """
    source = _tree_root(source, name="snapshot source")
    destination = _tree_root(destination, name="snapshot destination", allow_missing=True)
    _separate_roots(source, destination)
    if destination.exists():
        raise SnapshotError("snapshot destination already exists; choose a fresh path")
    total_bytes = 0
    total_files = 0
    destination.mkdir(parents=True, mode=0o700)
    try:
        for path in _iter_files(source, excludes):
            relative = _relative(source, path)
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            size = path.stat().st_size
            if total_files + 1 > max_files:
                raise SnapshotError(f"snapshot exceeds the {max_files} file bound")
            if total_bytes + size > max_bytes:
                raise SnapshotError(f"snapshot exceeds the {max_bytes} byte bound")
            shutil.copy2(path, target)
            total_files += 1
            total_bytes += size
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return SnapshotInfo(root=destination, files=total_files, bytes=total_bytes, method="copy")


@dataclass
class FileDiff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    contents: dict[str, str] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed or self.modified)

    def summary(self) -> dict[str, Any]:
        return {
            "added": sorted(self.added),
            "removed": sorted(self.removed),
            "modified": sorted(self.modified),
            "changed": self.changed,
        }


def _file_map(root: Path, excludes: tuple[str, ...]) -> dict[str, tuple[str, int]]:
    """Map relative path to content digest and permission bits."""
    result: dict[str, tuple[str, int]] = {}
    for path in _iter_files(root, excludes):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(65536), b""):
                digest.update(chunk)
        result[_relative(root, path)] = (digest.hexdigest(), stat.S_IMODE(path.stat().st_mode))
    return result


def _read_text_limited(path: Path) -> str | None:
    try:
        if path.stat().st_size > _MAX_TEXT_BYTES:
            return None
        with path.open("rb") as stream:
            content = stream.read(_MAX_TEXT_BYTES + 1)
        if len(content) > _MAX_TEXT_BYTES or b"\0" in content:
            return None
        return content.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def diff_trees(
    before: str | Path,
    after: str | Path,
    *,
    excludes: tuple[str, ...] = DEFAULT_EXCLUDES,
) -> FileDiff:
    """Report the file-level difference between two trees (no Git required).

    Added, removed and modified files are listed by relative path; modified
    text files additionally carry a bounded unified diff. Binary or oversized
    files are reported as modified without an inline diff.
    """
    before = _tree_root(before, name="diff before")
    after = _tree_root(after, name="diff after")
    before_map = _file_map(before, excludes)
    after_map = _file_map(after, excludes)
    diff = FileDiff()
    for relative in sorted(after_map):
        if relative not in before_map:
            diff.added.append(relative)
        elif before_map[relative] != after_map[relative]:
            diff.modified.append(relative)
    for relative in sorted(before_map):
        if relative not in after_map:
            diff.removed.append(relative)
    remaining = _MAX_TOTAL_DIFF_CHARS
    for relative in diff.modified:
        if remaining <= 0:
            break
        old_text = _read_text_limited(Path(before) / relative)
        new_text = _read_text_limited(Path(after) / relative)
        if old_text is None or new_text is None:
            continue
        unified = difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{relative}", tofile=f"b/{relative}",
        )
        text = "".join(unified)
        limit = min(_MAX_DIFF_CHARS, remaining)
        if len(text) > limit:
            marker = "\n... diff truncated ...\n"
            text = text[:limit - len(marker)] + marker if limit >= len(marker) else ""
        if text:
            diff.contents[relative] = text
            remaining -= len(text)
    return diff


def _copy_atomic(source: Path, destination: Path) -> None:
    """Replace a regular file, rather than writing through an existing inode."""
    fd, temporary = tempfile.mkstemp(prefix=".mcp-lab-copy-", dir=destination.parent)
    os.close(fd)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)


def mirror(
    source: str | Path,
    target: str | Path,
    *,
    excludes: tuple[str, ...] = DEFAULT_EXCLUDES,
) -> FileDiff:
    """Make *target* match *source* for every non-excluded path.

    Used both to apply a work area to the project and to roll a project back
    to a snapshot. Excluded paths in *target* are left untouched (a snapshot
    never carries caches or dependencies, so mirroring must not delete them
    from the project). Files present in *target* but absent from *source* are
    removed; files in *source* are copied over. Returns the file-level diff
    that was applied.
    """
    source = _tree_root(source, name="mirror source")
    target = _tree_root(target, name="mirror target", allow_missing=True)
    _separate_roots(source, target)
    before = _file_map(target, excludes) if target.exists() else {}
    after = _file_map(source, excludes)
    # Preflight shape conflicts and unsupported entries before touching either
    # tree. File/directory conversions require a separate explicit operation.
    for relative in after:
        destination = target / relative
        if destination.exists() and not destination.is_file():
            raise SnapshotError(f"file/directory conflict: {relative}")
        for parent in destination.parents:
            if parent == target:
                break
            if parent.exists() and not parent.is_dir():
                raise SnapshotError(f"file/directory conflict: {relative}")
    target.mkdir(parents=True, mode=0o700, exist_ok=True)
    applied = FileDiff()
    # Copy first: a failed replacement must not also remove unrelated files.
    # This is per-file atomic, not an all-or-nothing transaction. The caller
    # must keep a recoverable snapshot and implement crash reconciliation.
    for relative, fingerprint in sorted(after.items()):
        if before.get(relative) == fingerprint:
            continue
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        _copy_atomic(source / relative, destination)
        (applied.added if relative not in before else applied.modified).append(relative)
    for relative in sorted(before.keys() - after.keys()):
        (target / relative).unlink()
        applied.removed.append(relative)
    return applied
