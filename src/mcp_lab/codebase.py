"""MCP Lab-owned Codebase Memory indexing and exact-revision receipts."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

import anyio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from mcp_lab._process import ProcessRunnerError, run_bounded_process
from mcp_lab.artifacts import component_install_evidence
from mcp_lab.projects import catalog_git_paths
from mcp_lab.state import Workspace, WorkspaceResolutionError, resolve_workspace

_SCHEMA = 1
_MAX_RECEIPT = 64 * 1024
_MAX_OUTPUT = 2 * 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_MODES = {"fast", "moderate", "full"}
_SCOUT_CONNECT_TIMEOUT = 20
_SCOUT_TOOL_TIMEOUT = 90


class CodebaseMemoryError(RuntimeError):
    """A managed Codebase Memory operation failed or lacked trustworthy evidence."""


def _root(path: Path) -> Path:
    try:
        root = path.expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise CodebaseMemoryError("selected root does not exist or cannot be resolved safely") from exc
    if not root.is_dir():
        raise CodebaseMemoryError("selected root is not a directory")
    return root


def _registered_workspace(workspace_id: str) -> tuple[Workspace, Path]:
    """Adapt the shared workspace resolver to Codebase Memory's domain error."""
    try:
        return resolve_workspace(workspace_id)
    except WorkspaceResolutionError as exc:
        raise CodebaseMemoryError(str(exc)) from exc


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


def _ensure_shared_state_root(path: Path, *, create: bool) -> None:
    """Validate the shared Broker/Core state root without changing its mode."""
    if path.is_symlink():
        raise CodebaseMemoryError(f"refusing symlinked MCP Lab state path: {path}")
    if create:
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise CodebaseMemoryError("cannot create MCP Lab shared state root") from exc
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        if create:
            raise CodebaseMemoryError("MCP Lab shared state root was not created")
        return
    except OSError as exc:
        raise CodebaseMemoryError("MCP Lab shared state root is unsafe") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode):
            raise CodebaseMemoryError("MCP Lab shared state root is not a directory")
        getuid = getattr(os, "getuid", None)
        if getuid is not None and info.st_uid != getuid():
            raise CodebaseMemoryError("MCP Lab shared state root is not owned by the current user")
        mode = stat.S_IMODE(info.st_mode)
        if mode not in (0o700, 0o2710):
            raise CodebaseMemoryError(
                "MCP Lab shared state root must have safe mode 0700 or 2710"
            )
    finally:
        os.close(descriptor)


def _state(product: Path, workspace: Path, *, create: bool) -> tuple[Path, Path, Path]:
    state = product / ".state" / "codebase-memory"
    receipts = state / "receipts"
    _ensure_shared_state_root(product / ".state", create=create)
    dirs = (state, state / "home", state / "cache", receipts)
    for directory in dirs:
        _ensure_private_directory(directory, create=create)
    project_id = "mcp-lab-" + hashlib.sha256(os.fsencode(str(workspace))).hexdigest()[:16]
    return state, receipts / f"{project_id}.json", receipts / f"{project_id}.lock"

def _run(argv: list[str], cwd: Path, env: dict[str, str], timeout: int, label: str) -> str:
    """Run fixed argv with shared deadlines, output bounds and process-tree cleanup."""
    try:
        result = run_bounded_process(
            argv,
            cwd=cwd,
            environment=env,
            timeout_seconds=timeout,
            max_stream_output_bytes=_MAX_OUTPUT,
        )
    except ProcessRunnerError as exc:
        raise CodebaseMemoryError(f"{label} {exc}") from exc

    stdout = result.stdout.strip()
    stderr = result.stderr.strip()
    if result.returncode:
        detail = stderr[-3000:] or stdout[-3000:]
        raise CodebaseMemoryError(f"{label} failed (exit {result.returncode}): {detail}")
    return stdout


def _git_snapshot(workspace: Path) -> dict[str, Any]:
    env = {
        "PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
    }
    git = ["git", "-c", "core.fsmonitor=false"]
    if catalog_git_paths(workspace):
        git.extend(("-c", f"safe.directory={workspace}"))
    # Resolve root and HEAD together. Explicitly disable repository fsmonitor
    # helpers so status checks never execute project-configured commands.
    identity = _run(
        [*git, "rev-parse", "--show-toplevel", "HEAD"],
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
        [*git, "status", "--porcelain=v1", "--untracked-files=normal"],
        workspace, env, 20, "Git working tree",
    )
    return {
        "head_sha": head, "clean": not status,
        "status_sha256": hashlib.sha256(status.encode()).hexdigest(),
        "status_preview": status[:2000],
    }




def _installed_binary(product: Path) -> tuple[Path, str, str, str]:
    manifest_path = product / "versions" / "components.lock.json"
    evidence = component_install_evidence(
        product,
        "codebase-memory",
        manifest_path=manifest_path if manifest_path.is_file() else None,
    )
    if evidence is None:
        raise CodebaseMemoryError(
            "Codebase Memory is not installed; run mcp-lab components install codebase-memory"
        )
    return evidence.binary, evidence.version, evidence.artifact_sha256, evidence.binary_sha256


def _env(product: Path, workspace: Path) -> dict[str, str]:
    state, receipt, _ = _state(product, workspace, create=True)
    runtime = state / "runtime"
    # Leave room for the upstream coordination socket name in Linux's sockaddr_un.
    if len(os.fsencode(runtime)) > 48:
        identity = hashlib.sha256(os.fsencode(str(product))).hexdigest()[:16]
        runtime = Path("/tmp") / f"mcp-lab-cbm-{os.getuid()}-{identity}"
    _ensure_private_directory(runtime, create=True)
    # A host reboot or a crashed operation leaves the binary's coordination
    # locks behind; reap the unheld ones so the next call re-establishes a
    # fresh cohort instead of failing exact-build admission.
    _reap_stale_runtime(runtime)
    environment = {
        "PATH": os.defpath, "HOME": str(state / "home"),
        "TMPDIR": str(runtime), "CBM_CACHE_DIR": str(state / "cache"),
        "CBM_RUNTIME_DIR": str(runtime), "CBM_ALLOWED_ROOT": str(workspace),
        "CBM_LOG_LEVEL": "warn",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
    }
    trusted_paths = catalog_git_paths(workspace)
    if trusted_paths:
        config = receipt.with_suffix(".gitconfig")
        # Native Scout drops command-scoped Git settings. A private config
        # preserves exact trust through its Git subprocesses.
        if not config.is_file():
            descriptor, filename = tempfile.mkstemp(prefix=".scout-git-", dir=config.parent)
            os.close(descriptor)
            temporary = Path(filename)
            try:
                _run(["git", "config", "--file", filename, "core.fsmonitor", "false"],
                     config.parent, environment, 10, "configure Scout Git")
                for path in trusted_paths:
                    _run(["git", "config", "--file", filename, "--add", "safe.directory", str(path)],
                         config.parent, environment, 10, "configure Scout Git ownership")
                os.replace(temporary, config)
            finally:
                temporary.unlink(missing_ok=True)
        environment["GIT_CONFIG_GLOBAL"] = str(config)
    return environment


_CBM_PROFILES = {
    "index_repository": "all",
    "index_status": "scout",
    "check_index_coverage": "scout",
    "search_graph": "scout",
    "trace_path": "scout",
}


def _decode_tool_payload(
    tool: str,
    *,
    is_error: object,
    structured: object,
    content: object,
) -> str:
    """Normalize one MCP result while preserving the adapter output budget."""
    if is_error:
        raise CodebaseMemoryError(f"Codebase Memory {tool} returned an MCP error")
    if isinstance(structured, dict) and isinstance(structured.get("result"), dict):
        structured = structured["result"]
    if structured is not None:
        text = json.dumps(structured, ensure_ascii=False)
    else:
        if content is None:
            blocks = []
        elif isinstance(content, list):
            blocks = content
        else:
            raise CodebaseMemoryError(f"Codebase Memory {tool} returned an invalid content envelope")
        parts = []
        for item in blocks:
            if isinstance(item, dict):
                kind, value = item.get("type"), item.get("text")
            else:
                kind, value = getattr(item, "type", None), getattr(item, "text", None)
            if kind == "text" and isinstance(value, str):
                parts.append(value)
        text = "\n".join(parts)
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and isinstance(parsed.get("result"), dict):
                text = json.dumps(parsed["result"], ensure_ascii=False)
        except json.JSONDecodeError:
            pass
    if len(text.encode("utf-8")) > _MAX_OUTPUT:
        raise CodebaseMemoryError(f"Codebase Memory {tool} exceeded the output limit")
    return text


def _decode_tool_envelope(tool: str, envelope: object) -> str:
    if not isinstance(envelope, dict):
        raise CodebaseMemoryError(f"Codebase Memory {tool} returned invalid JSON")
    return _decode_tool_payload(
        tool,
        is_error=envelope.get("isError"),
        structured=envelope.get("structuredContent"),
        content=envelope.get("content"),
    )


def _cbm(
    binary: Path, workspace: Path, env: dict[str, str],
    tool: str, arguments: dict[str, Any], timeout: int = 90,
) -> str:
    profile = _CBM_PROFILES.get(tool)
    if profile is None:
        raise CodebaseMemoryError(f"unsupported Codebase Memory operation: {tool}")
    raw = _run(
        [str(binary), f"--tool-profile={profile}", "cli", "--quiet", "--json", tool,
         json.dumps(arguments, separators=(",", ":"), sort_keys=True)],
        workspace, env, timeout, f"Codebase Memory {tool}",
    )
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CodebaseMemoryError(f"Codebase Memory {tool} returned invalid JSON") from exc
    return _decode_tool_envelope(tool, envelope)


def _scout_query(
    binary: Path,
    workspace: Path,
    env: dict[str, str],
    project_id: str,
    coverage_paths: tuple[str, ...],
    operation: str,
    arguments: dict[str, Any],
) -> str:
    """Validate coverage and run one graph operation in a scoped Scout session."""
    if operation not in {"search_graph", "trace_path"}:
        raise CodebaseMemoryError(f"unsupported Codebase Memory operation: {operation}")
    if not coverage_paths or len(coverage_paths) > 128:
        raise CodebaseMemoryError("one to 128 verified coverage paths are required")
    coverage_arguments = {
        "project": project_id,
        "paths": list(coverage_paths),
        "path_limit": len(coverage_paths),
        "format": "json",
    }

    async def execute() -> dict[str, str]:
        parameters = StdioServerParameters(
            command=str(binary),
            args=["--tool-profile=scout"],
            env=env,
            cwd=str(workspace),
        )
        async with stdio_client(parameters) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                with anyio.fail_after(_SCOUT_CONNECT_TIMEOUT):
                    await session.initialize()
                with anyio.fail_after(_SCOUT_TOOL_TIMEOUT):
                    coverage_result = await session.call_tool("check_index_coverage", coverage_arguments)
                try:
                    coverage_raw = _decode_tool_payload(
                        "check_index_coverage",
                        is_error=coverage_result.is_error,
                        structured=coverage_result.structured_content,
                        content=coverage_result.content,
                    )
                    _validate_coverage_response(coverage_paths, coverage_raw)
                except CodebaseMemoryError as exc:
                    return {"coverage_error": str(exc)}
                with anyio.fail_after(_SCOUT_TOOL_TIMEOUT):
                    graph_result = await session.call_tool(operation, arguments)
                try:
                    graph_raw = _decode_tool_payload(
                        operation,
                        is_error=graph_result.is_error,
                        structured=graph_result.structured_content,
                        content=graph_result.content,
                    )
                except CodebaseMemoryError as exc:
                    return {"graph_error": str(exc)}
                return {"graph": graph_raw}

    try:
        result = anyio.run(execute)
    except TimeoutError as exc:
        raise CodebaseMemoryError("Codebase Memory Scout session timed out") from exc
    except Exception as exc:
        if _contains_timeout(exc):
            raise CodebaseMemoryError("Codebase Memory Scout session timed out") from exc
        raise CodebaseMemoryError(
            f"Codebase Memory Scout session failed ({type(exc).__name__})"
        ) from exc
    if "coverage_error" in result:
        raise CodebaseMemoryError(result["coverage_error"])
    if "graph_error" in result:
        raise CodebaseMemoryError(result["graph_error"])
    return result["graph"]


def _contains_timeout(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_contains_timeout(nested) for nested in exc.exceptions)
    return False


def _validate_coverage_response(
    paths: tuple[str, ...],
    raw: str,
) -> dict[str, dict[str, Any]]:
    """Validate complete native coverage metadata for exact requested paths."""
    if not paths:
        return {}
    if len(paths) > 128:
        raise CodebaseMemoryError("at most 128 exact coverage paths can be checked in one request")
    requested = set(paths)
    if len(requested) != len(paths):
        raise CodebaseMemoryError("requested Codebase Memory coverage paths must be unique")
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
        or type(result.get("path_total")) is not int
        or result.get("path_total") != len(paths)
        or type(result.get("path_returned")) is not int
        or result.get("path_returned") != len(paths)
        or result.get("path_has_more") is not False
    ):
        raise CodebaseMemoryError(
            "Codebase Memory coverage metadata or exact path totals are incomplete or do not match the request"
        )
    rows = result["paths"]
    if len(rows) != len(paths):
        raise CodebaseMemoryError("Codebase Memory coverage must return exactly one row per requested path")
    verified: dict[str, dict[str, Any]] = {}
    for item in rows:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise CodebaseMemoryError("Codebase Memory coverage contains a malformed path row")
        path = item["path"]
        if path not in requested:
            raise CodebaseMemoryError(f"Codebase Memory coverage returned an unrequested path: {path}")
        if path in verified:
            raise CodebaseMemoryError(f"Codebase Memory coverage returned a duplicate path: {path}")
        if item.get("requested_path") != path:
            raise CodebaseMemoryError(f"Codebase Memory coverage request/path mismatch for {path}")
        if (
            item.get("freshness") != "metadata_match"
            or item.get("status") != "no_recorded_issue"
        ):
            raise CodebaseMemoryError(f"Codebase Memory coverage is not fresh and complete for {path}")
        verified[path] = item
    missing = requested.difference(verified)
    if missing:
        raise CodebaseMemoryError(
            "Codebase Memory coverage omitted requested paths: " + ", ".join(sorted(missing))
        )
    return verified


def _coverage_status_map(
    binary: Path,
    workspace: Path,
    env: dict[str, str],
    project_id: str,
    paths: tuple[str, ...],
) -> dict[str, dict[str, Any]]:
    """Verify up to 128 exact paths with one native coverage process."""
    if not paths:
        return {}
    if len(paths) > 128:
        raise CodebaseMemoryError("at most 128 exact coverage paths can be checked in one request")
    if len(set(paths)) != len(paths):
        raise CodebaseMemoryError("requested Codebase Memory coverage paths must be unique")
    raw = _cbm(binary, workspace, env, "check_index_coverage", {
        "project": project_id,
        "paths": list(paths),
        "path_limit": len(paths),
        "format": "json",
    })
    return _validate_coverage_response(paths, raw)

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


def _flock_unheld(path: Path) -> bool:
    """True when no live process holds an exclusive flock on path."""
    descriptor = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(descriptor)


def _reap_stale_runtime(runtime: Path) -> int:
    """Remove Codebase Memory daemon locks that no live process holds.

    The binary leaves its coordination locks behind after a normal exit, a
    crash or a host reboot. A lock whose flock is unheld is stale; clearing
    the daemon directory lets the next operation re-establish a fresh cohort.
    A directory with any held lock belongs to a live operation and is kept,
    so parallel indexing never reaps an active cohort. Receipts, cache and
    the index are never touched. Returns the number of files removed.
    """
    if not runtime.is_dir():
        return 0
    removed = 0
    with _lock(runtime / ".mcp-lab-reap.lock"):
        for daemon_dir in sorted(runtime.glob("cbm-daemon-*")):
            if not daemon_dir.is_dir():
                continue
            locks = sorted(daemon_dir.glob("*.lock"))
            if any(not _flock_unheld(lock) for lock in locks):
                continue
            for path in sorted(daemon_dir.iterdir()):
                if path.is_file():
                    path.unlink()
                    removed += 1
    return removed

def index_workspace(
    product_root: Path,
    workspace_id: str,
    *,
    mode: str = "fast",
    coverage_paths: tuple[str, ...],
    expected_head_sha: str | None = None,
    reuse_fresh: bool = False,
) -> dict[str, Any]:
    """Index one explicitly selected clean Git workspace and publish its receipt.

    When expected_head_sha is supplied, the caller's source revision is an
    optimistic concurrency precondition. A stale agent context never indexes
    a newer checkout silently.
    """
    if type(reuse_fresh) is not bool:
        raise CodebaseMemoryError("reuse_fresh must be a boolean")
    if not isinstance(mode, str) or mode not in _MODES:
        raise CodebaseMemoryError(f"unsupported index mode: {mode}")
    if expected_head_sha is not None and (
        not isinstance(expected_head_sha, str)
        or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", expected_head_sha)
    ):
        raise CodebaseMemoryError("expected_head_sha must be a full Git object ID")
    product = _root(product_root)
    _, workspace = _registered_workspace(workspace_id)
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
        if expected_head_sha is not None and before["head_sha"] != expected_head_sha:
            raise CodebaseMemoryError("Git HEAD differs from expected_head_sha; refresh the workspace context before indexing")
        if reuse_fresh:
            status, _, _ = _index_status_resolved(product, workspace, coverage_paths=paths)
            receipt = status.get("receipt")
            if status["fresh"] and receipt and receipt["index_mode"] == mode:
                after = _git_snapshot(workspace)
                if (after["head_sha"] != before["head_sha"] or not after["clean"]
                        or after["status_sha256"] != before["status_sha256"]
                        or receipt["git_head_sha"] != before["head_sha"]):
                    raise CodebaseMemoryError("Git changed during index reuse; refresh workspace context")
                return receipt
        binary, version, artifact_sha, binary_sha = _installed_binary(product)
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


def _index_status_resolved(
    product: Path,
    workspace: Path,
    *,
    coverage_paths: tuple[str, ...] = (),
) -> tuple[dict[str, Any], Path | None, dict[str, str] | None]:
    """Check a previously resolved workspace without reopening the registry or resolving paths again."""
    try:
        root_info = workspace.lstat()
    except OSError as exc:
        raise CodebaseMemoryError("registered workspace path changed or is no longer available") from exc
    if not stat.S_ISDIR(root_info.st_mode):
        raise CodebaseMemoryError("registered workspace path changed or is no longer a real directory")
    _, receipt_path, _ = _state(product, workspace, create=False)
    receipt = _read_receipt(receipt_path)
    if receipt is None:
        return {"status": "missing", "fresh": False, "reasons": ["no_index_receipt"]}, None, None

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

    requested = tuple(dict.fromkeys(coverage_paths))
    if len(requested) > 128:
        raise CodebaseMemoryError("at most 128 exact coverage paths can be checked in one request")
    env: dict[str, str] | None = None
    if not reasons:
        env = _env(product, workspace)
        for path in requested:
            if receipt["coverage"].get(path) != "metadata_match":
                reasons.append(f"coverage_not_recorded:{path}")
        if requested and not reasons:
            try:
                _coverage_status_map(binary, workspace, env, project_id, requested)
            except CodebaseMemoryError:
                reasons.extend(f"coverage_stale:{path}" for path in requested)

    return {
        "status": "fresh" if not reasons else "stale",
        "fresh": not reasons,
        "reasons": reasons,
        "receipt": receipt,
    }, binary, env


def _index_status(
    product_root: Path,
    workspace_id: str,
    *,
    coverage_paths: tuple[str, ...] = (),
) -> tuple[dict[str, Any], Path | None]:
    """Resolve and verify a workspace for standalone CLI status checks."""
    product = _root(product_root)
    _, workspace = _registered_workspace(workspace_id)
    requested = tuple(dict.fromkeys(_coverage_path(workspace, path) for path in coverage_paths))
    result, binary, _ = _index_status_resolved(product, workspace, coverage_paths=requested)
    return result, binary


def index_status(
    product_root: Path,
    workspace_id: str,
    *,
    coverage_paths: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Fail closed unless receipt, Git revision, installed binary and requested coverage match."""
    result, _ = _index_status(product_root, workspace_id, coverage_paths=coverage_paths)
    return result


def query_graph(
    product_root: Path,
    workspace_id: str,
    *,
    operation: str,
    coverage_paths: tuple[str, ...],
    query: str = "",
    function_name: str = "",
    direction: str = "both",
    depth: int = 3,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Run a bounded read-only Scout query against a fresh registered workspace."""
    product = _root(product_root)
    registered, workspace = _registered_workspace(workspace_id)
    paths = tuple(dict.fromkeys(_coverage_path(workspace, item) for item in coverage_paths))
    if not paths or len(paths) > 128:
        raise CodebaseMemoryError("one to 128 verified coverage paths are required")

    if operation == "search_graph":
        if not isinstance(query, str) or not query.strip() or len(query) > 512:
            raise CodebaseMemoryError("search query must contain 1-512 characters")
        if any(ord(character) < 32 or ord(character) == 127 for character in query):
            raise CodebaseMemoryError("search query must not contain control characters")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise CodebaseMemoryError("search limit must be an integer from 1 to 500")
        if type(offset) is not int or not 0 <= offset <= 2**63 - 1 - limit:
            raise CodebaseMemoryError("invalid Scout page offset")
    elif operation == "trace_path":
        if not isinstance(function_name, str) or not function_name.strip() or len(function_name) > 256:
            raise CodebaseMemoryError("function name must contain 1-256 characters")
        if any(ord(character) < 32 or ord(character) == 127 for character in function_name):
            raise CodebaseMemoryError("function name must not contain control characters")
        if direction not in {"inbound", "outbound", "both"}:
            raise CodebaseMemoryError("trace direction must be inbound, outbound or both")
        if offset != 0:
            raise CodebaseMemoryError("offset applies only to graph search")
        if type(depth) is not int or not 1 <= depth <= 15:
            raise CodebaseMemoryError("trace depth must be an integer from 1 to 15")
        if type(limit) is not int or not 1 <= limit <= 5000:
            raise CodebaseMemoryError("trace limit must be an integer from 1 to 5000")
    else:
        raise CodebaseMemoryError(f"unsupported graph operation: {operation}")

    status, binary, env = _index_status_resolved(product, workspace, coverage_paths=())
    if not status["fresh"]:
        raise CodebaseMemoryError("Codebase Memory evidence is stale: " + ", ".join(status["reasons"]))
    if binary is None:
        raise CodebaseMemoryError("verified Codebase Memory binary is unavailable")

    receipt = status["receipt"]
    missing_coverage = [
        path for path in paths
        if receipt["coverage"].get(path) != "metadata_match"
    ]
    if missing_coverage:
        reasons = ", ".join(f"coverage_not_recorded:{path}" for path in missing_coverage)
        raise CodebaseMemoryError("Codebase Memory evidence is stale: " + reasons)

    arguments: dict[str, Any] = {"project": receipt["project_id"], "format": "json"}
    if operation == "search_graph":
        arguments.update({"query": query, "limit": limit, "offset": offset})
    else:
        arguments.update({
            "function_name": function_name,
            "direction": direction,
            "depth": depth,
            "limit": limit,
        })
    if env is None:
        raise CodebaseMemoryError("verified Codebase Memory environment is unavailable")
    raw = _scout_query(
        binary,
        workspace,
        env,
        receipt["project_id"],
        paths,
        operation,
        arguments,
    )
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CodebaseMemoryError(f"Codebase Memory {operation} returned invalid JSON") from exc
    if not isinstance(result, dict):
        raise CodebaseMemoryError(f"Codebase Memory {operation} returned an invalid result")
    if operation == "search_graph":
        columns = result.get("cols")
        rows = result.get("rows")
        if not isinstance(columns, list) or not isinstance(rows, list):
            raise CodebaseMemoryError("Codebase Memory search returned an unsupported row schema")
        file_column = next((name for name in ("file", "file_path", "path") if name in columns), None)
        if file_column is None:
            raise CodebaseMemoryError("Codebase Memory search result has no file-path column")
        upstream_has_more = result.get("has_more")
        if not isinstance(upstream_has_more, bool):
            raise CodebaseMemoryError("Codebase Memory search returned invalid pagination metadata")
        file_index = columns.index(file_column)
        allowed = set(paths)
        verified_rows = []
        for row in rows:
            if not isinstance(row, list) or len(row) <= file_index or not isinstance(row[file_index], str):
                continue
            candidate = Path(row[file_index])
            if candidate.is_absolute():
                try:
                    relative = candidate.relative_to(workspace).as_posix()
                except ValueError:
                    continue
            else:
                relative = candidate.as_posix().removeprefix("./")
            if relative in allowed:
                verified_rows.append(row)
        if upstream_has_more and not rows:
            raise CodebaseMemoryError("Codebase Memory returned a non-advancing page")
        result["next_offset"] = offset + len(rows) if upstream_has_more else None
        result["unfiltered_total"] = result.get("total")
        result["unfiltered_has_more"] = upstream_has_more
        result["rows"] = verified_rows
        result["total"] = len(verified_rows)
        result["returned"] = len(verified_rows)
        result["count"] = len(verified_rows)
        result["total_relation"] = "gte" if upstream_has_more else "eq"
        # Filtering one upstream page cannot prove that later pages contain no
        # additional verified rows. Preserve the upstream continuation signal.
        result["has_more"] = upstream_has_more
        result["truncated"] = upstream_has_more
        result["verified_only"] = True
        result["verified_results_complete"] = offset == 0 and not upstream_has_more
    return {
        "workspace_id": registered.id,
        "workspace_name": registered.name,
        "project_id": receipt["project_id"],
        "git_head_sha": receipt["git_head_sha"],
        "verified_coverage": list(paths),
        "navigation_only": operation == "trace_path",
        "graph_result": result,
    }
