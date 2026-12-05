"""MCP Lab-owned Codebase Memory indexing and exact-revision receipts."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import selectors
import subprocess
import tempfile
import time
from contextlib import contextmanager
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
_GIT_SHA = re.compile(r"^[0-9a-f]{40,64}$")
_MODES = {"fast", "moderate", "full"}


class CodebaseMemoryError(RuntimeError):
    """A managed Codebase Memory operation failed or lacked trustworthy evidence."""


def _root(path: Path) -> Path:
    try:
        root = path.expanduser().resolve(strict=True)
    except OSError as exc:
        raise CodebaseMemoryError("selected root does not exist") from exc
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


def _state(product: Path, workspace: Path, *, create: bool) -> tuple[Path, Path, Path]:
    state = product / ".state" / "codebase-memory"
    receipts = state / "receipts"
    dirs = (product / ".state", state, state / "home", state / "cache", state / "runtime", receipts)
    for directory in dirs:
        if directory.is_symlink():
            raise CodebaseMemoryError(f"refusing symlinked MCP Lab state path: {directory}")
        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            directory.chmod(0o700)
        elif directory.exists() and not directory.is_dir():
            raise CodebaseMemoryError(f"MCP Lab state path is not a directory: {directory}")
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
    if tool not in {"index_repository", "index_status", "check_index_coverage"}:
        raise CodebaseMemoryError(f"unsupported Codebase Memory operation: {tool}")
    raw = _run(
        [str(binary), "--tool-profile=all", "cli", "--quiet", "--json", tool,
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
    except OSError as exc:
        raise CodebaseMemoryError(f"coverage path does not exist: {value}") from exc
    return relative.as_posix()


def _read_receipt(path: Path) -> dict[str, Any] | None:
    if path.is_symlink():
        raise CodebaseMemoryError("refusing symlinked Codebase Memory receipt")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > _MAX_RECEIPT:
        raise CodebaseMemoryError("Codebase Memory receipt is not a bounded regular file")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CodebaseMemoryError("Codebase Memory receipt is malformed") from exc
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data.get("schema_version") != _SCHEMA:
        raise CodebaseMemoryError("Codebase Memory receipt has an unsupported schema")
    for key, pattern in (
        ("git_head_sha", _GIT_SHA),
        ("working_tree_status_sha256", _SHA256),
        ("codebase_memory_artifact_sha256", _SHA256),
        ("codebase_memory_binary_sha256", _SHA256),
    ):
        if not isinstance(data.get(key), str) or not pattern.fullmatch(data[key]):
            raise CodebaseMemoryError(f"Codebase Memory receipt has an invalid {key}")
    if (
        not isinstance(data.get("canonical_root"), str)
        or not isinstance(data.get("project_id"), str)
        or not isinstance(data.get("codebase_memory_version"), str)
        or data.get("working_tree_clean") is not True
        or data.get("index_mode") not in _MODES
        or not isinstance(data.get("indexed_at"), str)
        or not isinstance(data.get("coverage"), dict)
    ):
        raise CodebaseMemoryError("Codebase Memory receipt is incomplete")
    return data


def _write_receipt(path: Path, data: dict[str, Any]) -> None:
    if path.is_symlink():
        raise CodebaseMemoryError("refusing to replace symlinked Codebase Memory receipt")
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
        directory_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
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
    if path.is_symlink():
        raise CodebaseMemoryError("refusing symlinked Codebase Memory index lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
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
    if mode not in _MODES:
        raise CodebaseMemoryError(f"unsupported index mode: {mode}")
    product = _root(product_root)
    _, workspace = _registered_workspace(workspace_id)
    binary, version, artifact_sha, binary_sha = _installed_binary(product)
    paths = tuple(dict.fromkeys(_coverage_path(workspace, p) for p in coverage_paths))
    if not paths:
        raise CodebaseMemoryError("at least one coverage path is required")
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

        coverage: dict[str, str] = {}
        for path in paths:
            result_text = _cbm(binary, workspace, env, "check_index_coverage", {
                "project": project_id, "paths": [path], "format": "json",
            })
            if path not in result_text or "metadata_match" not in result_text:
                raise CodebaseMemoryError(f"Codebase Memory did not confirm fresh coverage for {path}")
            coverage[path] = "metadata_match"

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


def index_status(
    product_root: Path,
    workspace_id: str,
    *,
    coverage_paths: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Fail closed unless receipt, Git revision, installed binary and requested coverage match."""
    product = _root(product_root)
    _, workspace = _registered_workspace(workspace_id)
    _, receipt_path, _ = _state(product, workspace, create=False)
    receipt = _read_receipt(receipt_path)
    if receipt is None:
        return {"status": "missing", "fresh": False, "reasons": ["no_index_receipt"]}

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

    requested = tuple(dict.fromkeys(_coverage_path(workspace, p) for p in coverage_paths))
    if not reasons:
        env = _env(product, workspace)
        for path in requested:
            if receipt["coverage"].get(path) != "metadata_match":
                reasons.append(f"coverage_not_recorded:{path}")
                continue
            result_text = _cbm(binary, workspace, env, "check_index_coverage", {
                "project": project_id, "paths": [path], "format": "json",
            })
            if path not in result_text or "metadata_match" not in result_text:
                reasons.append(f"coverage_stale:{path}")

    return {
        "status": "fresh" if not reasons else "stale",
        "fresh": not reasons,
        "reasons": reasons,
        "receipt": receipt,
    }


def require_fresh_index(
    product_root: Path,
    workspace_id: str,
    *,
    coverage_paths: tuple[str, ...],
) -> dict[str, Any]:
    result = index_status(product_root, workspace_id, coverage_paths=coverage_paths)
    if not result["fresh"]:
        raise CodebaseMemoryError("Codebase Memory evidence is stale: " + ", ".join(result["reasons"]))
    return result["receipt"]
