"""MCP Lab-owned Codebase Memory indexing and exact-revision receipts."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import selectors
import subprocess
import stat
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

from mcp_lab.artifacts import component_install_status, linux_architecture
from mcp_lab.components import load_manifest
from mcp_lab.state import Workspace, get_workspace

_SCHEMA = 1
_MAX_RECEIPT = 64 * 1024
_MAX_OUTPUT = 2 * 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_MODES = {"fast", "moderate", "full"}
_MAINTENANCE_TOOLS = {"index_repository"}
_SCOUT_TOOLS = {
    "index_status", "check_index_coverage", "search_graph", "trace_path",
    "get_code_snippet", "get_file_outline",
}


class CodebaseMemoryError(RuntimeError):
    """A managed Codebase Memory operation failed or lacked trustworthy evidence."""


@dataclass(frozen=True)
class _FreshIndexContext:
    product_root: Path
    workspace_root: Path
    workspace_id: str
    project_id: str
    receipt: dict[str, Any]
    binary: Path
    environment: dict[str, str]


def _root(path: Path) -> Path:
    try:
        root = path.expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise CodebaseMemoryError("selected root does not exist or cannot be resolved safely") from exc
    if not root.is_dir():
        raise CodebaseMemoryError("selected root is not a directory")
    return root


def _registered_workspace(workspace_id: str) -> tuple[Workspace, Path]:
    """Resolve a workspace ID and reject paths that drifted after registration."""
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise CodebaseMemoryError("a registered workspace ID is required")
    workspace = get_workspace(workspace_id)
    if workspace is None:
        raise CodebaseMemoryError(f"workspace is not registered: {workspace_id}")
    registered_path = Path(workspace.path)
    try:
        resolved = registered_path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise CodebaseMemoryError("registered workspace no longer exists or cannot be resolved") from exc
    if not resolved.is_dir() or str(resolved) != workspace.path:
        raise CodebaseMemoryError(
            "registered workspace path changed or is no longer canonical; register it again explicitly"
        )
    return workspace, resolved


def _ensure_private_directory(path: Path, *, create: bool) -> None:
    if path.is_symlink():
        raise CodebaseMemoryError(f"refusing symlinked MCP Lab state path: {path}")
    if create:
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise CodebaseMemoryError(f"cannot create MCP Lab state directory: {path.name}") from exc
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        if create:
            raise CodebaseMemoryError(f"MCP Lab state directory was not created: {path.name}")
        return
    except OSError as exc:
        raise CodebaseMemoryError(f"MCP Lab state directory is unsafe: {path.name}") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode):
            raise CodebaseMemoryError(f"MCP Lab state path is not a directory: {path.name}")
        getuid = getattr(os, "getuid", None)
        if getuid is not None and info.st_uid != getuid():
            raise CodebaseMemoryError(f"MCP Lab state directory is not owned by the current user: {path.name}")
        if stat.S_IMODE(info.st_mode) != 0o700:
            if not create:
                raise CodebaseMemoryError(f"MCP Lab state directory must have exact owner-only mode 0700: {path.name}")
            os.fchmod(descriptor, 0o700)
            info = os.fstat(descriptor)
            if stat.S_IMODE(info.st_mode) != 0o700:
                raise CodebaseMemoryError(f"could not secure MCP Lab state directory: {path.name}")
    finally:
        os.close(descriptor)


def _state(product: Path, workspace: Path, *, create: bool) -> tuple[Path, Path, Path]:
    state = product / ".state" / "codebase-memory"
    receipts = state / "receipts"
    dirs = (product / ".state", state, state / "home", state / "cache", state / "runtime", receipts)
    for directory in dirs:
        _ensure_private_directory(directory, create=create)
    project_id = "mcp-lab-" + hashlib.sha256(os.fsencode(str(workspace))).hexdigest()[:16]
    return state, receipts / f"{project_id}.json", receipts / f"{project_id}.lock"

def _run(argv: list[str], cwd: Path, env: dict[str, str], timeout: int, label: str) -> str:
    """Run fixed argv with a deadline and memory-bounded stdout/stderr."""
    try:
        process = subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise CodebaseMemoryError(f"{label} could not start: {type(exc).__name__}") from exc

    selector = selectors.DefaultSelector()
    streams = {"stdout": process.stdout, "stderr": process.stderr}
    output = {"stdout": bytearray(), "stderr": bytearray()}
    deadline = time.monotonic() + timeout
    try:
        for name, stream in streams.items():
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)

        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            for key, _ in selector.select(remaining):
                name = key.data
                remaining_bytes = _MAX_OUTPUT - len(output[name])
                chunk = os.read(key.fd, min(65536, remaining_bytes + 1))
                if not chunk:
                    selector.unregister(key.fileobj)
                    key.fileobj.close()
                    continue
                output[name].extend(chunk)
                if len(output[name]) > _MAX_OUTPUT:
                    raise CodebaseMemoryError(f"{label} exceeded the {name} output limit")

        process.wait(timeout=max(0.0, deadline - time.monotonic()))
    except TimeoutError as exc:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        process.wait()
        raise CodebaseMemoryError(f"{label} timed out after {timeout}s") from exc
    except subprocess.TimeoutExpired as exc:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        process.wait()
        raise CodebaseMemoryError(f"{label} timed out after {timeout}s") from exc
    except Exception:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        process.wait()
        raise
    finally:
        for stream in streams.values():
            if stream is not None and not stream.closed:
                stream.close()
        selector.close()

    stdout = output["stdout"].decode("utf-8", errors="replace").strip()
    stderr = output["stderr"].decode("utf-8", errors="replace").strip()
    if process.returncode:
        detail = stderr[-3000:] or stdout[-3000:]
        raise CodebaseMemoryError(f"{label} failed (exit {process.returncode}): {detail}")
    return stdout


def _git_snapshot(workspace: Path) -> dict[str, Any]:
    env = {
        "PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
    }
    # Resolve root and HEAD together. Explicitly disable repository fsmonitor
    # helpers so status checks never execute project-configured commands.
    identity = _run(
        ["git", "-c", "core.fsmonitor=false", "rev-parse", "--show-toplevel", "HEAD"],
        workspace, env, 10, "Git repository identity",
    )
    identity_lines = [line.strip() for line in identity.splitlines() if line.strip()]
    if len(identity_lines) != 2:
        raise CodebaseMemoryError("Git returned an invalid repository identity")
    top, head = identity_lines
    try:
        git_root = Path(top).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise CodebaseMemoryError("Git repository root cannot be resolved safely") from exc
    if git_root != workspace:
        raise CodebaseMemoryError("select the Git repository root, not a nested directory")
    if not _GIT_SHA.fullmatch(head):
        raise CodebaseMemoryError("Git returned an invalid HEAD revision")
    status = _run(
        ["git", "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "--untracked-files=normal"],
        workspace, env, 20, "Git working tree",
    )
    return {
        "head_sha": head, "clean": not status,
        "status_sha256": hashlib.sha256(status.encode()).hexdigest(),
        "status_preview": status[:2000],
    }




def _installed_binary(product: Path) -> tuple[Path, str, str, str]:
    manifest_path = product / "versions" / "components.lock.json"
    manifest = load_manifest(manifest_path if manifest_path.is_file() else None)
    component = next(item for item in manifest["components"] if item["id"] == "codebase-memory")
    artifact = component["artifacts"][linux_architecture()]
    binary = component_install_status(
        product, "codebase-memory",
        manifest_path=manifest_path if manifest_path.is_file() else None,
    )
    if binary is None:
        raise CodebaseMemoryError(
            "Codebase Memory is not installed; run mcp-lab components install codebase-memory"
        )
    install_receipt = binary.parent.parent / "install.json"
    if install_receipt.is_symlink() or not install_receipt.is_file() or install_receipt.stat().st_size > _MAX_RECEIPT:
        raise CodebaseMemoryError("Codebase Memory installation receipt is missing or unsafe")
    try:
        data = json.loads(install_receipt.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CodebaseMemoryError("Codebase Memory installation receipt is malformed") from exc
    binary_sha = data.get("binary_sha256") if isinstance(data, dict) else None
    if not isinstance(binary_sha, str) or not _SHA256.fullmatch(binary_sha):
        raise CodebaseMemoryError("Codebase Memory installation receipt lacks a binary digest")
    # component_install_status already verified the full binary digest.
    return binary, component["version"], artifact["sha256"], binary_sha


def _env(product: Path, workspace: Path) -> dict[str, str]:
    state, _, _ = _state(product, workspace, create=True)
    return {
        "PATH": os.defpath, "HOME": str(state / "home"),
        "TMPDIR": str(state / "runtime"), "CBM_CACHE_DIR": str(state / "cache"),
        "CBM_RUNTIME_DIR": str(state / "runtime"), "CBM_ALLOWED_ROOT": str(workspace),
        "CBM_LOG_LEVEL": "warn",
    }


def _cbm(
    binary: Path, workspace: Path, env: dict[str, str],
    tool: str, arguments: dict[str, Any], timeout: int = 90,
) -> str:
    if tool not in _MAINTENANCE_TOOLS | _SCOUT_TOOLS:
        raise CodebaseMemoryError(f"unsupported Codebase Memory operation: {tool}")
    profile = "all" if tool in _MAINTENANCE_TOOLS else "scout"
    raw = _run(
        [str(binary), f"--tool-profile={profile}", "cli", "--quiet", "--json", tool,
         json.dumps(arguments, separators=(",", ":"), sort_keys=True)],
        workspace, env, timeout, f"Codebase Memory {tool}",
    )
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CodebaseMemoryError(f"Codebase Memory {tool} returned invalid JSON") from exc
    if not isinstance(envelope, dict) or envelope.get("isError"):
        raise CodebaseMemoryError(f"Codebase Memory {tool} returned an MCP error")
    structured = envelope.get("structuredContent")
    if isinstance(structured, dict) and isinstance(structured.get("result"), dict):
        structured = structured["result"]
    if structured is not None:
        return json.dumps(structured, ensure_ascii=False)
    text = "\n".join(
        item.get("text", "") for item in envelope.get("content", [])
        if isinstance(item, dict) and item.get("type") == "text"
    )
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("result"), dict):
            return json.dumps(parsed["result"], ensure_ascii=False)
    except json.JSONDecodeError:
        pass
    return text


def _coverage_status_map(
    binary: Path,
    workspace: Path,
    env: dict[str, str],
    project_id: str,
    paths: tuple[str, ...],
) -> dict[str, dict[str, Any]]:
    if not paths:
        return {}
    if len(paths) > 128:
        raise CodebaseMemoryError("at most 128 exact coverage paths can be checked in one request")
    raw = _cbm(binary, workspace, env, "check_index_coverage", {
        "project": project_id,
        "paths": list(paths),
        "path_limit": len(paths),
        "format": "json",
    })
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CodebaseMemoryError("Codebase Memory coverage returned invalid JSON") from exc
    if not isinstance(result, dict) or not isinstance(result.get("paths"), list):
        raise CodebaseMemoryError("Codebase Memory coverage response has no path results")
    metadata = result.get("metadata")
    if (
        not isinstance(metadata, dict)
        or metadata.get("generation_matches") is not True
        or metadata.get("hash_records_complete") is not True
        or type(result.get("path_returned")) is not int
        or result.get("path_returned") != len(paths)
    ):
        raise CodebaseMemoryError("Codebase Memory coverage metadata is incomplete or does not match the index")
    verified: dict[str, dict[str, Any]] = {}
    for item in result["paths"]:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            verified[item["path"]] = item
    for path in paths:
        item = verified.get(path)
        if (
            item is None
            or item.get("freshness") != "metadata_match"
            or item.get("status") != "no_recorded_issue"
        ):
            raise CodebaseMemoryError(f"Codebase Memory coverage is not fresh and complete for {path}")
    return verified


def _coverage_path(


def _coverage_path(workspace: Path, value: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value or "\\" in value:
        raise CodebaseMemoryError("coverage paths must be repository-relative")
    relative = PurePosixPath(value)
    if relative.is_absolute() or ".." in relative.parts or value.startswith("-"):
        raise CodebaseMemoryError(f"unsafe coverage path: {value}")
    current = workspace
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise CodebaseMemoryError(f"coverage path crosses a symlink: {value}")
    try:
        if not current.resolve(strict=True).is_relative_to(workspace):
            raise CodebaseMemoryError(f"coverage path escapes workspace: {value}")
    except (OSError, RuntimeError) as exc:
        raise CodebaseMemoryError(f"coverage path does not exist or cannot resolve safely: {value}") from exc
    return relative.as_posix()


def _validate_receipt(data: object) -> dict[str, Any]:
    required_fields = {
        "schema_version", "project_id", "canonical_root", "git_head_sha",
        "working_tree_clean", "working_tree_status_sha256", "codebase_memory_version",
        "codebase_memory_artifact_sha256", "codebase_memory_binary_sha256",
        "index_mode", "indexed_at", "coverage",
    }
    if not isinstance(data, dict) or set(data) != required_fields:
        raise CodebaseMemoryError("Codebase Memory receipt fields do not match schema version 1")
    if type(data.get("schema_version")) is not int or data["schema_version"] != _SCHEMA:
        raise CodebaseMemoryError("Codebase Memory receipt has an unsupported schema")
    project_id = data.get("project_id")
    if not isinstance(project_id, str) or not re.fullmatch(r"mcp-lab-[0-9a-f]{16}", project_id):
        raise CodebaseMemoryError("Codebase Memory receipt has an invalid project identity")
    canonical_root = data.get("canonical_root")
    if not isinstance(canonical_root, str) or not Path(canonical_root).is_absolute():
        raise CodebaseMemoryError("Codebase Memory receipt has an invalid canonical root")
    if not isinstance(data.get("git_head_sha"), str) or not _GIT_SHA.fullmatch(data["git_head_sha"]):
        raise CodebaseMemoryError("Codebase Memory receipt has an invalid Git HEAD")
    if data.get("working_tree_clean") is not True:
        raise CodebaseMemoryError("Codebase Memory receipt does not describe a clean working tree")
    if data.get("working_tree_status_sha256") != hashlib.sha256(b"").hexdigest():
        raise CodebaseMemoryError("clean Codebase Memory receipt has an invalid working-tree digest")
    for key in ("codebase_memory_artifact_sha256", "codebase_memory_binary_sha256"):
        if not isinstance(data.get(key), str) or not _SHA256.fullmatch(data[key]):
            raise CodebaseMemoryError(f"Codebase Memory receipt has an invalid {key}")
    version = data.get("codebase_memory_version")
    if not isinstance(version, str) or not version.strip() or len(version) > 64:
        raise CodebaseMemoryError("Codebase Memory receipt has an invalid component version")
    mode = data.get("index_mode")
    if not isinstance(mode, str) or mode not in _MODES:
        raise CodebaseMemoryError("Codebase Memory receipt has an invalid index mode")
    indexed_at = data.get("indexed_at")
    if not isinstance(indexed_at, str):
        raise CodebaseMemoryError("Codebase Memory receipt has an invalid index timestamp")
    try:
        timestamp = datetime.fromisoformat(indexed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CodebaseMemoryError("Codebase Memory receipt timestamp is malformed") from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise CodebaseMemoryError("Codebase Memory receipt timestamp must include a timezone")
    coverage = data.get("coverage")
    if not isinstance(coverage, dict) or not coverage:
        raise CodebaseMemoryError("Codebase Memory receipt must contain verified coverage")
    for path, result in coverage.items():
        if (
            not isinstance(path, str) or not path or "\x00" in path or "\\" in path
            or path.startswith("-") or result != "metadata_match"
        ):
            raise CodebaseMemoryError("Codebase Memory receipt contains unsafe or unverified coverage")
        relative = PurePosixPath(path)
        if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != path:
            raise CodebaseMemoryError("Codebase Memory receipt contains unsafe coverage path")
    return data


def _read_receipt(path: Path) -> dict[str, Any] | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CodebaseMemoryError("Codebase Memory receipt cannot be safely opened (symlink or permission error)") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise CodebaseMemoryError("Codebase Memory receipt is not a regular file")
        getuid = getattr(os, "getuid", None)
        if getuid is not None and info.st_uid != getuid():
            raise CodebaseMemoryError("Codebase Memory receipt is not owned by the current user")
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise CodebaseMemoryError("Codebase Memory receipt must have exact owner-only mode 0600")
        if info.st_size > _MAX_RECEIPT:
            raise CodebaseMemoryError("Codebase Memory receipt exceeds its size limit")
        raw_buffer = bytearray()
        while len(raw_buffer) <= _MAX_RECEIPT:
            remaining = _MAX_RECEIPT + 1 - len(raw_buffer)
            if remaining <= 0:
                break
            chunk = os.read(descriptor, min(65536, remaining))
            if not chunk:
                break
            raw_buffer.extend(chunk)
        raw = bytes(raw_buffer)
    finally:
        os.close(descriptor)
    if len(raw) > _MAX_RECEIPT:
        raise CodebaseMemoryError("Codebase Memory receipt exceeds its size limit")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CodebaseMemoryError("Codebase Memory receipt is malformed UTF-8 JSON") from exc
    return _validate_receipt(data)

def _write_receipt(path: Path, data: dict[str, Any]) -> None:
    _validate_receipt(data)
    try:
        existing = path.lstat()
    except FileNotFoundError:
        existing = None
    except OSError as exc:
        raise CodebaseMemoryError("cannot inspect existing Codebase Memory receipt") from exc
    if existing is not None:
        if not stat.S_ISREG(existing.st_mode):
            raise CodebaseMemoryError("existing Codebase Memory receipt must be a regular file")
        getuid = getattr(os, "getuid", None)
        if getuid is not None and existing.st_uid != getuid():
            raise CodebaseMemoryError("existing Codebase Memory receipt is not owned by the current user")
        if stat.S_IMODE(existing.st_mode) != 0o600:
            raise CodebaseMemoryError("existing Codebase Memory receipt must have exact owner-only mode 0600")
    encoded = (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if len(encoded) > _MAX_RECEIPT:
        raise CodebaseMemoryError("Codebase Memory receipt exceeds its size limit")
    fd, temp_name = tempfile.mkstemp(prefix=".index-receipt-", dir=path.parent)
    temp = Path(temp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        temp.unlink(missing_ok=True)
        raise

@contextmanager
def _lock(path: Path) -> Iterator[None]:
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise CodebaseMemoryError("cannot safely open Codebase Memory index lock") from exc
    locked = False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise CodebaseMemoryError("Codebase Memory index lock is not a regular file")
        getuid = getattr(os, "getuid", None)
        if getuid is not None and info.st_uid != getuid():
            raise CodebaseMemoryError("Codebase Memory index lock is not owned by the current user")
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        locked = True
        yield
    finally:
        if locked:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

def index_workspace(
    product_root: Path,
    workspace_id: str,
    *,
    mode: str = "fast",
    coverage_paths: tuple[str, ...],
) -> dict[str, Any]:
    """Index one explicitly selected clean Git workspace and publish its receipt."""
    if not isinstance(mode, str) or mode not in _MODES:
        raise CodebaseMemoryError(f"unsupported index mode: {mode}")
    product = _root(product_root)
    _, workspace = _registered_workspace(workspace_id)
    binary, version, artifact_sha, binary_sha = _installed_binary(product)
    paths = tuple(dict.fromkeys(_coverage_path(workspace, p) for p in coverage_paths))
    if not paths:
        raise CodebaseMemoryError("at least one coverage path is required")
    if len(paths) > 128:
        raise CodebaseMemoryError("at most 128 exact coverage paths can be indexed in one request")
    _, receipt_path, lock_path = _state(product, workspace, create=True)
    project_id = "mcp-lab-" + hashlib.sha256(os.fsencode(str(workspace))).hexdigest()[:16]

    with _lock(lock_path):
        before = _git_snapshot(workspace)
        if not before["clean"]:
            raise CodebaseMemoryError("refusing to index a dirty Git working tree: " + before["status_preview"])
        env = _env(product, workspace)
        for setting in ("watcher_enabled", "auto_watch", "auto_index"):
            _run([str(binary), "config", "set", setting, "false"], workspace, env, 20, f"disable {setting}")
        version_text = _run([str(binary), "--version"], workspace, env, 15, "Codebase Memory version")
        if version not in version_text:
            raise CodebaseMemoryError(f"installed Codebase Memory version does not match pinned {version}")

        indexed = _cbm(binary, workspace, env, "index_repository", {
            "repo_path": str(workspace), "name": project_id, "mode": mode, "persistence": False,
        }, timeout=900)
        try:
            result = json.loads(indexed)
        except json.JSONDecodeError as exc:
            raise CodebaseMemoryError("index_repository did not return a structured result") from exc
        if not isinstance(result, dict) or result.get("status") != "indexed":
            raise CodebaseMemoryError("Codebase Memory did not confirm a completed index")
        if result.get("project") not in (None, project_id):
            raise CodebaseMemoryError("Codebase Memory indexed an unexpected project")

        status = _cbm(binary, workspace, env, "index_status", {
            "project": project_id, "verbose": True, "format": "json",
        })
        if project_id not in status or str(workspace) not in status or before["head_sha"] not in status or "head_sha" not in status:
            raise CodebaseMemoryError("Codebase Memory status did not confirm the exact workspace and Git revision")

        _coverage_status_map(binary, workspace, env, project_id, paths)
        coverage = {path: "metadata_match" for path in paths}

        after = _git_snapshot(workspace)
        if after["head_sha"] != before["head_sha"] or not after["clean"] or after["status_sha256"] != before["status_sha256"]:
            raise CodebaseMemoryError("Git changed during indexing; no freshness receipt was published")

        receipt = {
            "schema_version": _SCHEMA,
            "project_id": project_id,
            "canonical_root": str(workspace),
            "git_head_sha": before["head_sha"],
            "working_tree_clean": True,
            "working_tree_status_sha256": before["status_sha256"],
            "codebase_memory_version": version,
            "codebase_memory_artifact_sha256": artifact_sha,
            "codebase_memory_binary_sha256": binary_sha,
            "index_mode": mode,
            "indexed_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "coverage": coverage,
        }
        _write_receipt(receipt_path, receipt)
        return receipt


def _freshness_context(
    product_root: Path,
    workspace_id: str,
    *,
    coverage_paths: tuple[str, ...] = (),
) -> tuple[dict[str, Any], _FreshIndexContext | None]:
    product = _root(product_root)
    _, workspace = _registered_workspace(workspace_id)
    _, receipt_path, _ = _state(product, workspace, create=False)
    receipt = _read_receipt(receipt_path)
    if receipt is None:
        return {"status": "missing", "fresh": False, "reasons": ["no_index_receipt"]}, None

    reasons: list[str] = []
    try:
        binary, version, artifact_sha, binary_sha = _installed_binary(product)
    except (OSError, RuntimeError) as exc:
        binary = None
        version = artifact_sha = binary_sha = ""
        reasons.append(f"component_unavailable:{type(exc).__name__}")

    project_id = "mcp-lab-" + hashlib.sha256(os.fsencode(str(workspace))).hexdigest()[:16]
    if receipt.get("canonical_root") != str(workspace):
        reasons.append("workspace_root_mismatch")
    if receipt.get("project_id") != project_id:
        reasons.append("project_id_mismatch")
    if receipt.get("working_tree_clean") is not True:
        reasons.append("receipt_not_clean")
    if binary is not None:
        if receipt.get("codebase_memory_version") != version:
            reasons.append("component_version_mismatch")
        if receipt.get("codebase_memory_artifact_sha256") != artifact_sha:
            reasons.append("component_artifact_mismatch")
        if receipt.get("codebase_memory_binary_sha256") != binary_sha:
            reasons.append("component_binary_mismatch")

    snapshot = _git_snapshot(workspace)
    if not snapshot["clean"]:
        reasons.append("working_tree_dirty")
    if receipt.get("git_head_sha") != snapshot["head_sha"]:
        reasons.append("git_revision_mismatch")
    if receipt.get("working_tree_status_sha256") != snapshot["status_sha256"]:
        reasons.append("working_tree_state_mismatch")

    requested = tuple(dict.fromkeys(_coverage_path(workspace, path) for path in coverage_paths))
    if len(requested) > 128:
        raise CodebaseMemoryError("at most 128 exact coverage paths can be checked in one request")

    environment: dict[str, str] | None = None
    if not reasons and binary is not None:
        for path in requested:
            if receipt["coverage"].get(path) != "metadata_match":
                reasons.append(f"coverage_not_recorded:{path}")
        if not reasons and requested:
            environment = _env(product, workspace)
            try:
                _coverage_status_map(binary, workspace, environment, project_id, requested)
            except CodebaseMemoryError:
                reasons.extend(f"coverage_stale:{path}" for path in requested)
    if not reasons and binary is not None:
        if environment is None:
            environment = _env(product, workspace)
        context = _FreshIndexContext(
            product_root=product,
            workspace_root=workspace,
            workspace_id=workspace_id,
            project_id=project_id,
            receipt=receipt,
            binary=binary,
            environment=environment,
        )
    else:
        context = None

    return {
        "status": "fresh" if not reasons else "stale",
        "fresh": not reasons,
        "reasons": reasons,
        "receipt": receipt,
    }, context


def index_status(
    product_root: Path,
    workspace_id: str,
    *,
    coverage_paths: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Fail closed unless receipt, Git revision, installed binary and requested coverage match."""
    result, _ = _freshness_context(product_root, workspace_id, coverage_paths=coverage_paths)
    return result


def require_fresh_index(
    product_root: Path,
    workspace_id: str,
    *,
    coverage_paths: tuple[str, ...],
) -> dict[str, Any]:
    result, context = _freshness_context(product_root, workspace_id, coverage_paths=coverage_paths)
    if context is None:
        raise CodebaseMemoryError("Codebase Memory evidence is stale: " + ", ".join(result["reasons"]))
    return context.receipt


def _require_graph_context(product_root: Path, workspace_id: str) -> _FreshIndexContext:
    result, context = _freshness_context(product_root, workspace_id)
    if context is None:
        raise CodebaseMemoryError("Codebase Memory graph evidence is stale: " + ", ".join(result["reasons"]))
    return context


def _parse_graph_result(raw: str, tool: str) -> dict[str, Any]:
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CodebaseMemoryError(f"Codebase Memory {tool} returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise CodebaseMemoryError(f"Codebase Memory {tool} returned an unexpected result")
    return result


def _extract_graph_paths(result: dict[str, Any], workspace: Path) -> tuple[str, ...]:
    paths: set[str] = set()
    path_keys = {"file", "file_path", "source_file", "relative_path"}

    def add_path(value: Any) -> None:
        if isinstance(value, str) and value:
            paths.add(_coverage_path(workspace, value))

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            columns = value.get("cols")
            rows = value.get("rows")
            if isinstance(columns, list) and isinstance(rows, list) and "file" in columns:
                file_index = columns.index("file")
                for row in rows:
                    if isinstance(row, list) and file_index < len(row):
                        add_path(row[file_index])
                    elif isinstance(row, dict):
                        add_path(row.get("file"))
            for key, child in value.items():
                if key in path_keys:
                    add_path(child)
                else:
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(result)
    return tuple(sorted(paths))


def _graph_result_is_empty(result: dict[str, Any]) -> bool:
    for key in ("returned", "count", "total"):
        value = result.get(key)
        if type(value) is int and value == 0:
            return True
    arrays = [
        result[key] for key in ("rows", "results", "callers", "callees", "nodes", "edges")
        if isinstance(result.get(key), list)
    ]
    return bool(arrays) and all(not value for value in arrays)


def _verify_graph_result_paths(
    context: _FreshIndexContext,
    result: dict[str, Any],
    tool: str,
) -> tuple[str, ...]:
    paths = _extract_graph_paths(result, context.workspace_root)
    if not paths:
        if _graph_result_is_empty(result):
            return ()
        raise CodebaseMemoryError(
            f"refusing to return {tool} evidence because its source paths cannot be verified"
        )
    for path in paths:
        if context.receipt["coverage"].get(path) != "metadata_match":
            raise CodebaseMemoryError(f"refusing to return stale or unrecorded graph evidence: {path}")
    _coverage_status_map(
        context.binary, context.workspace_root, context.environment, context.project_id, paths
    )
    return paths


def _graph_envelope(
    context: _FreshIndexContext,
    result: dict[str, Any],
    verified_paths: tuple[str, ...],
) -> dict[str, Any]:
    return {
        "workspace_id": context.workspace_id,
        "project_id": context.project_id,
        "git_head_sha": context.receipt["git_head_sha"],
        "verified_paths": list(verified_paths),
        "graph_result": result,
    }


def codebase_search(
    product_root: Path,
    workspace_id: str,
    query: str,
    *,
    limit: int = 20,
) -> dict[str, Any]:
    if not isinstance(query, str) or not query.strip() or len(query) > 512 or "\x00" in query:
        raise CodebaseMemoryError("search query must be non-empty and at most 512 characters")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise CodebaseMemoryError("search limit must be an integer from 1 to 50")
    context = _require_graph_context(product_root, workspace_id)
    raw = _cbm(context.binary, context.workspace_root, context.environment, "search_graph", {
        "project": context.project_id,
        "query": query.strip(),
        "limit": limit,
        "max_output_tokens": 4000,
        "format": "json",
    })
    result = _parse_graph_result(raw, "search_graph")
    paths = _verify_graph_result_paths(context, result, "search_graph")
    return _graph_envelope(context, result, paths)


def codebase_trace(
    product_root: Path,
    workspace_id: str,
    function_name: str,
    *,
    direction: str = "both",
    depth: int = 3,
    limit: int = 50,
) -> dict[str, Any]:
    if (
        not isinstance(function_name, str) or not function_name.strip()
        or len(function_name) > 512 or "\x00" in function_name
    ):
        raise CodebaseMemoryError("trace function name must be non-empty and at most 512 characters")
    if not isinstance(direction, str) or direction not in {"inbound", "outbound", "both"}:
        raise CodebaseMemoryError("trace direction must be inbound, outbound or both")
    if type(depth) is not int or not 1 <= depth <= 8:
        raise CodebaseMemoryError("trace depth must be an integer from 1 to 8")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise CodebaseMemoryError("trace limit must be an integer from 1 to 100")
    context = _require_graph_context(product_root, workspace_id)
    raw = _cbm(context.binary, context.workspace_root, context.environment, "trace_path", {
        "project": context.project_id,
        "function_name": function_name.strip(),
        "direction": direction,
        "depth": depth,
        "limit": limit,
        "max_output_tokens": 4000,
        "format": "json",
    })
    result = _parse_graph_result(raw, "trace_path")
    paths = _verify_graph_result_paths(context, result, "trace_path")
    return _graph_envelope(context, result, paths)


def codebase_snippet(
    product_root: Path,
    workspace_id: str,
    qualified_name: str,
    *,
    start_line: int | None = None,
    max_lines: int = 200,
) -> dict[str, Any]:
    if (
        not isinstance(qualified_name, str) or not qualified_name.strip()
        or len(qualified_name) > 512 or "\x00" in qualified_name
    ):
        raise CodebaseMemoryError("qualified name must be non-empty and at most 512 characters")
    if start_line is not None and (type(start_line) is not int or start_line < 1):
        raise CodebaseMemoryError("snippet start_line must be a positive integer")
    if type(max_lines) is not int or not 1 <= max_lines <= 500:
        raise CodebaseMemoryError("snippet max_lines must be an integer from 1 to 500")
    context = _require_graph_context(product_root, workspace_id)
    arguments: dict[str, Any] = {
        "project": context.project_id,
        "qualified_name": qualified_name.strip(),
        "max_lines": max_lines,
        "format": "json",
    }
    if start_line is not None:
        arguments["start_line"] = start_line
    raw = _cbm(context.binary, context.workspace_root, context.environment, "get_code_snippet", arguments)
    result = _parse_graph_result(raw, "get_code_snippet")
    paths = _verify_graph_result_paths(context, result, "get_code_snippet")
    return _graph_envelope(context, result, paths)


def codebase_file_outline(
    product_root: Path,
    workspace_id: str,
    file_path: str,
    *,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    if type(limit) is not int or not 1 <= limit <= 200:
        raise CodebaseMemoryError("outline limit must be an integer from 1 to 200")
    if type(offset) is not int or offset < 0:
        raise CodebaseMemoryError("outline offset must be a non-negative integer")
    result, context = _freshness_context(product_root, workspace_id, coverage_paths=(file_path,))
    if context is None:
        raise CodebaseMemoryError("Codebase Memory file evidence is stale: " + ", ".join(result["reasons"]))
    path = _coverage_path(context.workspace_root, file_path)
    raw = _cbm(context.binary, context.workspace_root, context.environment, "get_file_outline", {
        "project": context.project_id,
        "file_path": path,
        "limit": limit,
        "offset": offset,
        "format": "json",
    })
    outline = _parse_graph_result(raw, "get_file_outline")
    returned_paths = _extract_graph_paths(outline, context.workspace_root)
    if returned_paths and returned_paths != (path,):
        raise CodebaseMemoryError("Codebase Memory file outline returned a different source path")
    return _graph_envelope(context, outline, (path,))
