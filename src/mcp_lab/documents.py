"""Opt-in, read-only local document collections."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

_ENV = "MCP_LAB_DOCUMENT_COLLECTIONS_JSON"
_BASE = "MCP_LAB_DOCUMENT_COLLECTIONS_BASE"
_ID = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".org", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".html", ".htm", ".log", ".toml", ".ini", ".conf"}
_BLOCKED = {".git", ".beads", ".state", ".mcp-lab", ".ssh", ".aws", ".azure", ".kube", "secrets", "credentials", "node_modules"}
_SECRET = {".env", ".envrc", ".npmrc", ".pypirc", ".netrc", ".git-credentials", "credentials.json", "secrets.json", "id_rsa", "id_ed25519", "known_hosts"}
_SENSITIVE_NAME = re.compile(
    r"(?:^|[._-])(?:secrets?|credentials?|passwords?|tokens?|api[_-]?key|private[_-]?key"
    r"|id_rsa|id_ed25519|kubeconfig)(?:[._-]|$)"
)
_SECRET_SUFFIX = (".pem", ".key", ".p12", ".pfx", ".kubeconfig", ".token")
_MAX_CONFIG = 16 * 1024
_MAX_FILE = 256 * 1024
_MAX_PATH = 1024
_MAX_PATH_PARTS = 32


class DocumentCollectionError(ValueError):
    """A configured document collection cannot be read safely."""


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _root(raw: Any) -> Path:
    if not isinstance(raw, str) or not raw or len(raw) > 1024 or "\x00" in raw or not Path(raw).is_absolute():
        raise DocumentCollectionError("collection roots must be explicit absolute paths")
    path = Path(raw)
    if (str(path) != raw or path.anchor != "/" or len(path.parts) < 3
            or path in {Path.home(), Path.home().parent} or ".." in path.parts):
        raise DocumentCollectionError("collection root is too broad or non-canonical")
    try:
        raw.encode("utf-8")
        resolved, info = path.resolve(strict=True), path.lstat()
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise DocumentCollectionError("collection root is unavailable") from exc
    if resolved != path or not stat.S_ISDIR(info.st_mode):
        raise DocumentCollectionError("collection root must be a real directory without symlink components")
    return path


def _configured() -> dict[str, Path]:
    raw = os.environ.get(_ENV, "")
    if not raw:
        return {}
    try:
        if len(raw.encode("utf-8")) > _MAX_CONFIG:
            raise ValueError("too large")
        values = json.loads(raw, object_pairs_hook=_unique)
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise DocumentCollectionError("collection configuration must be a bounded JSON object") from exc
    if not isinstance(values, dict) or len(values) > 16:
        raise DocumentCollectionError("at most 16 named collections are supported")
    base_raw = os.environ.get(_BASE, "")
    base = _root(base_raw) if base_raw else None
    roots: dict[str, Path] = {}
    for name, value in values.items():
        if not isinstance(name, str) or not _ID.fullmatch(name):
            raise DocumentCollectionError("collection names must be lowercase identifiers")
        path = _root(value)
        if base is not None and base not in path.parents:
            raise DocumentCollectionError("collection root is outside its configured base")
        if any(path == old or path in old.parents or old in path.parents for old in roots.values()):
            raise DocumentCollectionError("collection roots must not overlap")
        roots[name] = path
    return roots


def list_collections() -> list[str]:
    """Return configured IDs, never host paths."""
    return sorted(_configured())


def _parts(value: str, *, empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, str) or len(value) > _MAX_PATH:
        raise DocumentCollectionError("path must be a bounded relative path")
    if value == "" and empty:
        return ()
    if not value or value.startswith("/") or "\\" in value or "\x00" in value:
        raise DocumentCollectionError("path must stay inside the collection")
    parts = value.split("/")
    if len(parts) > _MAX_PATH_PARTS:
        raise DocumentCollectionError("path has too many components")
    for part in parts:
        name = part.casefold()
        if not part or part in {".", ".."} or part.startswith(".") or name in _BLOCKED or name in _SECRET or any(ord(c) < 32 for c in part):
            raise DocumentCollectionError("hidden, credential and metadata paths are not readable")
        try:
            part.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise DocumentCollectionError("path must be UTF-8") from exc
        if name.endswith(_SECRET_SUFFIX) or _SENSITIVE_NAME.search(name):
            raise DocumentCollectionError("credential and key files are not readable")
    return tuple(parts)


def _open_dir(root: Path, parts: tuple[str, ...]) -> int:
    if os.name != "posix" or os.open not in getattr(os, "supports_dir_fd", set()):
        raise DocumentCollectionError("secure collection reads require POSIX descriptor-relative file access")
    if not all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")):
        raise DocumentCollectionError("secure collection reads require no-follow support")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd: int | None = None
    try:
        fd = os.open("/", flags)
        for part in (*root.parts[1:], *parts):
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except OSError as exc:
        if fd is not None:
            os.close(fd)
        raise DocumentCollectionError("collection directory is unavailable or contains a symlink") from exc


def _collection(name: str) -> Path:
    if not isinstance(name, str) or not _ID.fullmatch(name):
        raise DocumentCollectionError("invalid collection ID")
    root = _configured().get(name)
    if root is None:
        raise DocumentCollectionError("unknown or unconfigured collection")
    return root


def list_documents(collection_id: str, path: str = "") -> dict[str, Any]:
    """List bounded direct-child metadata only; no recursion or file bodies."""
    root = _collection(collection_id)
    parts = _parts(path, empty=True)
    max_child_length = _MAX_PATH - len(path) - bool(path) if len(parts) < _MAX_PATH_PARTS else 0
    fd = _open_dir(root, parts)
    entries, truncated = [], False
    try:
        with os.scandir(fd) as children:
            scanned = 0
            for child in children:
                if scanned >= 5000 or len(entries) >= 200:
                    truncated = True
                    break
                scanned += 1
                name = child.name
                if len(name) > max_child_length:
                    continue
                try:
                    _parts(name)
                except DocumentCollectionError:
                    continue
                try:
                    allowed_suffix = Path(name).suffix.casefold() in _SUFFIXES
                    if not allowed_suffix and not child.is_dir(follow_symlinks=False):
                        continue
                    info = child.stat(follow_symlinks=False)
                except OSError as exc:
                    raise DocumentCollectionError("collection changed while listing") from exc
                if stat.S_ISDIR(info.st_mode):
                    entries.append({"name": name, "kind": "directory"})
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and allowed_suffix:
                    entries.append({"name": name, "kind": "file", "size_bytes": info.st_size, "readable": info.st_size <= _MAX_FILE})
        entries.sort(key=lambda item: (item["name"].casefold(), item["name"]))
    except OSError as exc:
        raise DocumentCollectionError("collection directory is unavailable") from exc
    finally:
        os.close(fd)
    return {"collection_id": collection_id, "path": path, "entries": entries, "truncated": truncated}


def read_document(collection_id: str, path: str) -> dict[str, Any]:
    """Read one bounded regular UTF-8 text file without following links."""
    root, parts = _collection(collection_id), _parts(path)
    if Path(parts[-1]).suffix.casefold() not in _SUFFIXES:
        raise DocumentCollectionError("only allowlisted UTF-8 text formats are readable")
    parent, fd = _open_dir(root, parts[:-1]), None
    try:
        try:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise DocumentCollectionError("only regular single-link documents can be read")
            if before.st_size > _MAX_FILE:
                raise DocumentCollectionError("document exceeds the 256 KiB read limit")
            chunks, total = [], 0
            while True:
                chunk = os.read(fd, min(65536, _MAX_FILE + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > _MAX_FILE:
                    raise DocumentCollectionError("document exceeds the 256 KiB read limit")
            after = os.fstat(fd)
            identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            if after.st_nlink != 1 or identity(before) != identity(after) or total != after.st_size:
                raise DocumentCollectionError("document changed while being read")
        except OSError as exc:
            raise DocumentCollectionError("document is unavailable, unsafe or unreadable") from exc
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent)
    data = b"".join(chunks)
    if b"\x00" in data:
        raise DocumentCollectionError("binary documents are not readable as text")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError:
        raise DocumentCollectionError("document is not valid UTF-8 text") from None
    return {"collection_id": collection_id, "path": path, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "content": content}
