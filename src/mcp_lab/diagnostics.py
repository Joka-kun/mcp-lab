"""Fixed, read-only host diagnostics for the operator CLI."""
from __future__ import annotations

import os
import platform
import shutil
import stat
from pathlib import Path
from typing import Any

from mcp_lab.state import _assert_owned_private, default_state_dir


def _state_access(path: Path) -> str:
    try:
        _assert_owned_private(path, directory=True)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unavailable"
    return "available"


def _docker_socket() -> str:
    socket = Path("/var/run/docker.sock")
    try:
        mode = socket.stat().st_mode
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unavailable"
    if not stat.S_ISSOCK(mode):
        return "unavailable"
    return "writable" if os.access(socket, os.W_OK) else "not_writable"


def host_snapshot() -> dict[str, Any]:
    """Report only fixed indicators, without opening the Docker socket or initializing state."""
    root = default_state_dir()
    state = _state_access(root)
    return {
        "os": platform.system(),
        "architecture": platform.machine(),
        "logical_cpu_count": os.cpu_count(),
        "state_directory": state,
        "state_free_bytes": shutil.disk_usage(root).free if state == "available" else None,
        "docker_cli": shutil.which("docker", path=os.defpath) is not None,
        "docker_socket": _docker_socket(),
    }


def build_identity() -> dict[str, Any]:
    """Report the build Git SHA, state schema version and MCP interface version.

    This is the operator diagnostic path: it resolves the checkout revision
    with one bounded Git call. The lightweight MCP status snapshot never
    spawns a subprocess for these fields.
    """
    from mcp_lab.status import MCP_INTERFACE_VERSION, current_project_root
    from mcp_lab.state import _SCHEMA_VERSION

    git_sha = "unknown"
    try:
        from mcp_lab.git import run_git

        git_sha = run_git(current_project_root(), Path.home(), "rev-parse", "HEAD").strip() or "unknown"
    except (OSError, ValueError, RuntimeError):
        pass
    return {
        "git_sha": git_sha,
        "schema_version": _SCHEMA_VERSION,
        "mcp_interface_version": MCP_INTERFACE_VERSION,
    }
