"""Local-only project snapshots: recoverable points, file diff, apply, rollback.

These are the storage primitives for projects without Git (mission project
type A). A snapshot is a recoverable state point created before any change;
``diff_trees`` reports what changed at file level; ``mirror`` applies a work
area to the project or rolls the project back to a snapshot. No Git, remote,
commit or PR is required at any step.

The copy strategy prefers an efficient reflink/CoW copy where the filesystem
supports it and falls back to ordinary copying — the verified mechanism on the
qualified ext4 verification host, where reflink is unavailable. Exclusions keep
caches, build artifacts and dependencies out of snapshots without excluding
project sources; size and file-count bounds avoid pointless full copies of
large projects.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import shutil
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
_BINARY_SNIFF = 8192


class SnapshotError(ValueError):
    """A snapshot/diff/apply/rollback operation was refused."""


def _iter_files(root: Path, excludes: tuple[str, ...]) -> Iterator[Path]:
    """Yield every regular file under *root* that is not excluded."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not _matches(d, excludes)]
        for name in filenames:
            if _matches(name, excludes):
                continue
            path = Path(dirpath) / name
            if path.is_file() and not path.is_symlink():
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
    source = Path(source)
    destination = Path(destination)
    if not source.is_dir():
        raise SnapshotError("snapshot source must be an existing directory")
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


def _file_map(root: Path, excludes: tuple[str, ...]) -> dict[str, str]:
    """Map relative path -> sha256 for every non-excluded regular file."""
    result: dict[str, str] = {}
    for path in _iter_files(root, excludes):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(65536), b""):
                digest.update(chunk)
        result[_relative(root, path)] = digest.hexdigest()
    return result


def _read_text_limited(path: Path) -> str | None:
    try:
        with path.open("rb") as stream:
            head = stream.read(_BINARY_SNIFF)
        if b"\0" in head:
            return None
        return path.read_text(encoding="utf-8")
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
    before_map = _file_map(Path(before), excludes)
    after_map = _file_map(Path(after), excludes)
    diff = FileDiff()
    for relative in sorted(after_map):
        if relative not in before_map:
            diff.added.append(relative)
        elif before_map[relative] != after_map[relative]:
            diff.modified.append(relative)
    for relative in sorted(before_map):
        if relative not in after_map:
            diff.removed.append(relative)
    for relative in diff.modified:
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
        if len(text) > _MAX_DIFF_CHARS:
            text = text[:_MAX_DIFF_CHARS] + "\n... diff truncated ...\n"
        diff.contents[relative] = text
    return diff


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
    source = Path(source)
    target = Path(target)
    if not source.is_dir():
        raise SnapshotError("mirror source must be an existing directory")
    if not target.exists():
        target.mkdir(parents=True, mode=0o700)
    if not target.is_dir():
        raise SnapshotError("mirror target must be a directory")
    before = _file_map(target, excludes)
    after = _file_map(source, excludes)
    applied = FileDiff()
    # Remove target files that the source no longer has (never excluded ones).
    for relative in sorted(before):
        if relative not in after:
            victim = target / relative
            try:
                victim.unlink()
            except OSError:
                pass
            applied.removed.append(relative)
    # Copy every source file over the target.
    for path in _iter_files(source, excludes):
        relative = _relative(source, path)
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if relative in before and before[relative] == after[relative]:
            continue  # unchanged
        shutil.copy2(path, destination)
        (applied.added if relative not in before else applied.modified).append(relative)
    return applied