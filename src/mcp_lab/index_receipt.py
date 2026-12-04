"""Fail-closed, MCP Lab-owned freshness receipts for Codebase Memory indexes.

The receipt is lifecycle metadata only. Codebase Memory remains the sole owner
of the graph; this module binds successful indexing to an exact clean checkout.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import UUID

from mcp_lab.state import default_state_dir

_SCHEMA_VERSION = 1
_MAX_RECEIPT_BYTES = 64 * 1024
_MAX_GIT_OUTPUT_BYTES = 64 * 1024
_GIT_TIMEOUT_SECONDS = 5
_GIT_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_INDEX_MODES = {"fast", "full"}
_RECEIPT_FIELDS = {
    "schema_version",
    "workspace_id",
    "project_id",
    "workspace_root",
    "git_root",
    "git_head_sha",
    "clean_tree",
    "codebase_memory_version",
    "index_mode",
    "indexed_at",
}


class IndexReceiptError(RuntimeError):
    """Raised when an index receipt cannot be safely created or trusted."""


@dataclass(frozen=True, slots=True)
class GitSnapshot:
    workspace_root: str
    git_root: str
    head_sha: str
    clean_tree: bool


@dataclass(frozen=True, slots=True)
class IndexReceipt:
    schema_version: int
    workspace_id: str
    project_id: str
    workspace_root: str
    git_root: str
    git_head_sha: str
    clean_tree: bool
    codebase_memory_version: str
    index_mode: str
    indexed_at: str


@dataclass(frozen=True, slots=True)
class IndexFreshness:
    status: Literal["fresh", "missing", "stale", "invalid"]
    reason: str
    receipt: IndexReceipt | None = None

    @property
    def is_fresh(self) -> bool:
        return self.status == "fresh"


def _canonical_workspace_root(value: str | Path) -> Path:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        raise IndexReceiptError("workspace root must be an absolute path")
    try:
        root = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise IndexReceiptError("workspace root must exist and resolve safely") from exc
    if not root.is_dir():
        raise IndexReceiptError("workspace root must be an existing directory")
    return root


def _workspace_id(value: str) -> str:
    if not isinstance(value, str):
        raise IndexReceiptError("workspace ID must be a UUID string")
    try:
        normalized = str(UUID(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise IndexReceiptError("workspace ID must be a UUID string") from exc
    if normalized != value:
        raise IndexReceiptError("workspace ID must use canonical lowercase UUID form")
    return normalized


def _required_text(value: str, field: str, *, maximum: int = 128) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise IndexReceiptError(f"{field} must be a non-empty string of at most {maximum} characters")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise IndexReceiptError(f"{field} must not contain control characters")
    return value


def _run_git(root: Path, arguments: list[str]) -> str:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_")
    }
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    environment["GIT_CONFIG_GLOBAL"] = os.devnull
    try:
        result = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", *arguments],
            cwd=root,
            env=environment,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        raise IndexReceiptError("Git is required to verify Codebase Memory index freshness") from exc
    except subprocess.TimeoutExpired as exc:
        raise IndexReceiptError("Git checkout verification exceeded its time limit") from exc
    if len(result.stdout.encode("utf-8")) > _MAX_GIT_OUTPUT_BYTES:
        raise IndexReceiptError("Git checkout verification output exceeded its safety limit")
    if result.returncode != 0:
        detail = result.stderr.strip()[:512]
        raise IndexReceiptError(f"git {arguments[0]} failed: {detail or 'unknown error'}")
    return result.stdout.strip()


def capture_checkout(workspace_root: str | Path) -> GitSnapshot:
    """Capture canonical root, Git root, HEAD and clean/dirty state without writes."""
    root = _canonical_workspace_root(workspace_root)
    git_root_value = _run_git(root, ["rev-parse", "--show-toplevel"])
    try:
        git_root = Path(git_root_value).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise IndexReceiptError("Git repository root cannot be resolved") from exc
    if not root.is_relative_to(git_root):
        raise IndexReceiptError("workspace root is not contained by its Git repository")

    head_sha = _run_git(root, ["rev-parse", "--verify", "HEAD"])
    if not _GIT_SHA.fullmatch(head_sha):
        raise IndexReceiptError("Git returned an unsupported HEAD object ID")

    status = _run_git(root, ["status", "--porcelain=v1", "--untracked-files=normal"])
    return GitSnapshot(
        workspace_root=str(root),
        git_root=str(git_root),
        head_sha=head_sha,
        clean_tree=not bool(status),
    )


def _assert_private_directory(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.is_symlink():
            raise IndexReceiptError(f"index receipt directory must not be a symlink: {path.name}")
        info = path.lstat()
    except OSError as exc:
        raise IndexReceiptError(f"cannot access index receipt directory: {path.name}") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise IndexReceiptError(f"index receipt path is not a directory: {path.name}")
    getuid = getattr(os, "getuid", None)
    if getuid is not None and info.st_uid != getuid():
        raise IndexReceiptError(f"index receipt directory is not owned by the current user: {path.name}")
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise IndexReceiptError(f"index receipt directory must have exact owner-only mode 0700: {path.name}")


def _receipt_directory(state_dir: str | Path | None) -> Path:
    root = Path(state_dir).expanduser() if state_dir is not None else default_state_dir()
    if not root.is_absolute():
        raise IndexReceiptError("MCP Lab state directory must be absolute")
    _assert_private_directory(root)
    component_dir = root / "codebase-memory"
    _assert_private_directory(component_dir)
    receipt_dir = component_dir / "receipts"
    _assert_private_directory(receipt_dir)
    return receipt_dir


def _receipt_path(workspace_id: str, state_dir: str | Path | None) -> Path:
    identifier = _workspace_id(workspace_id)
    return _receipt_directory(state_dir) / f"{identifier}.json"


def _assert_private_file(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise IndexReceiptError("cannot inspect index receipt file") from exc
    if not stat.S_ISREG(info.st_mode):
        raise IndexReceiptError("index receipt must be a regular file, not a symlink or special file")
    getuid = getattr(os, "getuid", None)
    if getuid is not None and info.st_uid != getuid():
        raise IndexReceiptError("index receipt is not owned by the current user")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise IndexReceiptError("index receipt must have exact owner-only mode 0600")
    if info.st_size > _MAX_RECEIPT_BYTES:
        raise IndexReceiptError("index receipt exceeds the maximum permitted size")


def _parse_receipt(data: object) -> IndexReceipt:
    if not isinstance(data, dict) or set(data) != _RECEIPT_FIELDS:
        raise IndexReceiptError("index receipt fields do not match schema version 1")
    if type(data["schema_version"]) is not int or data["schema_version"] != _SCHEMA_VERSION:
        raise IndexReceiptError("unsupported index receipt schema version")
    workspace_id = _workspace_id(data["workspace_id"])
    project_id = _required_text(data["project_id"], "project ID")
    workspace_root = data["workspace_root"]
    git_root = data["git_root"]
    if not isinstance(workspace_root, str) or not Path(workspace_root).is_absolute():
        raise IndexReceiptError("receipt workspace root must be absolute")
    if not isinstance(git_root, str) or not Path(git_root).is_absolute():
        raise IndexReceiptError("receipt Git root must be absolute")
    head_sha = data["git_head_sha"]
    if not isinstance(head_sha, str) or not _GIT_SHA.fullmatch(head_sha):
        raise IndexReceiptError("receipt Git HEAD is invalid")
    if type(data["clean_tree"]) is not bool or data["clean_tree"] is not True:
        raise IndexReceiptError("receipt must describe a clean indexed checkout")
    version = _required_text(data["codebase_memory_version"], "Codebase Memory version", maximum=64)
    index_mode = data["index_mode"]
    if not isinstance(index_mode, str) or index_mode not in _INDEX_MODES:
        raise IndexReceiptError("receipt index mode must be fast or full")
    indexed_at = data["indexed_at"]
    if not isinstance(indexed_at, str):
        raise IndexReceiptError("receipt indexed_at must be an ISO-8601 timestamp")
    try:
        timestamp = datetime.fromisoformat(indexed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise IndexReceiptError("receipt indexed_at is not a valid ISO-8601 timestamp") from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise IndexReceiptError("receipt indexed_at must include a timezone")
    return IndexReceipt(
        schema_version=_SCHEMA_VERSION,
        workspace_id=workspace_id,
        project_id=project_id,
        workspace_root=workspace_root,
        git_root=git_root,
        git_head_sha=head_sha,
        clean_tree=True,
        codebase_memory_version=version,
        index_mode=index_mode,
        indexed_at=indexed_at,
    )


def read_index_receipt(
    workspace_id: str,
    *,
    state_dir: str | Path | None = None,
) -> IndexReceipt:
    """Read and strictly validate one owner-only workspace receipt."""
    path = _receipt_path(workspace_id, state_dir)
    try:
        _assert_private_file(path)
        raw = path.read_bytes()
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise IndexReceiptError("cannot read index receipt") from exc
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IndexReceiptError("index receipt is not valid UTF-8 JSON") from exc
    return _parse_receipt(data)


def _write_index_receipt(receipt: IndexReceipt, state_dir: str | Path | None) -> Path:
    directory = _receipt_directory(state_dir)
    target = directory / f"{receipt.workspace_id}.json"
    if target.is_symlink():
        raise IndexReceiptError("existing index receipt must not be a symlink")
    if target.exists():
        _assert_private_file(target)

    payload = json.dumps(asdict(receipt), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    encoded = payload.encode("utf-8")
    if len(encoded) > _MAX_RECEIPT_BYTES:
        raise IndexReceiptError("index receipt exceeds the maximum permitted size")

    descriptor, temporary_name = tempfile.mkstemp(prefix=".index-receipt-", dir=directory)
    temporary_path = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, target)
        directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass
    return target


def record_successful_index(
    workspace_id: str,
    project_id: str,
    workspace_root: str | Path,
    *,
    codebase_memory_version: str,
    index_mode: str,
    before: GitSnapshot,
    state_dir: str | Path | None = None,
) -> IndexReceipt:
    """Atomically record a successful index only if the checkout stayed unchanged.

    Call this only after Codebase Memory indexing and required verification calls
    have succeeded. The before snapshot must be captured immediately before the
    index operation; a changed or dirty checkout never receives a fresh receipt.
    """
    identifier = _workspace_id(workspace_id)
    project = _required_text(project_id, "project ID")
    version = _required_text(codebase_memory_version, "Codebase Memory version", maximum=64)
    if not isinstance(index_mode, str) or index_mode not in _INDEX_MODES:
        raise IndexReceiptError("index mode must be fast or full")
    if not isinstance(before, GitSnapshot) or not before.clean_tree:
        raise IndexReceiptError("indexing must start from a clean Git checkout")

    root = _canonical_workspace_root(workspace_root)
    if str(root) != before.workspace_root:
        raise IndexReceiptError("pre-index snapshot belongs to a different workspace root")
    after = capture_checkout(root)
    if not after.clean_tree or after != before:
        raise IndexReceiptError("workspace changed during indexing; no fresh receipt was written")

    receipt = IndexReceipt(
        schema_version=_SCHEMA_VERSION,
        workspace_id=identifier,
        project_id=project,
        workspace_root=before.workspace_root,
        git_root=before.git_root,
        git_head_sha=before.head_sha,
        clean_tree=True,
        codebase_memory_version=version,
        index_mode=index_mode,
        indexed_at=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )
    _write_index_receipt(receipt, state_dir)
    return receipt


def check_index_freshness(
    workspace_id: str,
    project_id: str,
    workspace_root: str | Path,
    *,
    codebase_memory_version: str,
    state_dir: str | Path | None = None,
) -> IndexFreshness:
    """Fail closed unless receipt, root, Git revision, clean state and version match."""
    try:
        receipt = read_index_receipt(workspace_id, state_dir=state_dir)
    except FileNotFoundError:
        return IndexFreshness("missing", "no successful index receipt exists")
    except (OSError, ValueError, IndexReceiptError) as exc:
        return IndexFreshness("invalid", f"index receipt cannot be trusted: {exc}")

    try:
        current = capture_checkout(workspace_root)
    except (OSError, ValueError, IndexReceiptError) as exc:
        return IndexFreshness("stale", f"current workspace cannot be verified: {exc}", receipt)

    if receipt.workspace_id != workspace_id:
        return IndexFreshness("stale", "receipt belongs to a different workspace", receipt)
    if receipt.project_id != project_id:
        return IndexFreshness("stale", "Codebase Memory project identity changed", receipt)
    if receipt.workspace_root != current.workspace_root:
        return IndexFreshness("stale", "workspace root changed", receipt)
    if receipt.git_root != current.git_root:
        return IndexFreshness("stale", "Git repository root changed", receipt)
    if not current.clean_tree:
        return IndexFreshness("stale", "workspace has uncommitted or untracked changes", receipt)
    if receipt.git_head_sha != current.head_sha:
        return IndexFreshness("stale", "Git HEAD differs from the indexed revision", receipt)
    if receipt.codebase_memory_version != codebase_memory_version:
        return IndexFreshness("stale", "Codebase Memory version differs from the indexed version", receipt)
    return IndexFreshness("fresh", "receipt matches the current clean checkout", receipt)
