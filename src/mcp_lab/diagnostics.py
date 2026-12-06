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
    """Compare the stamped build identity with the live checkout.

    The stamped fields (product, MCP contract and schema versions, build
    Git SHA) come from the immutable build record without a Git call. The
    checkout revision is resolved with one bounded Git call so an operator
    sees drift between a deployed stamp and a live checkout.
    """
    from mcp_lab.build import stamp

    identity = stamp()
    checkout_sha = "unknown"
    try:
        from mcp_lab.git import run_git
        from mcp_lab.status import current_project_root

        checkout_sha = run_git(current_project_root(), Path.home(), "rev-parse", "HEAD").strip() or "unknown"
    except (OSError, ValueError, RuntimeError):
        pass
    identity["checkout_git_sha"] = checkout_sha
    identity["git_sha_drift"] = (
        identity["git_sha"] != "unknown"
        and checkout_sha != "unknown"
        and identity["git_sha"] != checkout_sha
    )
    return identity
