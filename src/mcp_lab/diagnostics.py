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


def host_snapshot(*, docker_path: str | None = os.defpath) -> dict[str, Any]:
    """Report only fixed indicators, without opening the Docker socket or initializing state."""
    root = default_state_dir()
    state = _state_access(root)
    return {
        "os": platform.system(),
        "architecture": platform.machine(),
        "logical_cpu_count": os.cpu_count(),
        "state_directory": state,
        "state_free_bytes": shutil.disk_usage(root).free if state == "available" else None,
        "docker_cli": shutil.which("docker", path=docker_path) is not None,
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


def _doctor_findings(layered: dict[str, Any], report: dict[str, Any]) -> list[dict[str, Any]]:
    """Explain each check: what, where, why, severity and the operator action."""
    findings: list[dict[str, Any]] = []
    installation = layered["installation"]
    services = layered["services"]
    core = layered["core"]
    components = layered["developer_components"]
    installed = installation["status"] == "installed"

    findings.append({
        "check": "docker_cli",
        "where": "host",
        "status": "ok" if report.get("docker_cli") else "warning",
        "detail": "Docker CLI is on PATH." if report.get("docker_cli") else "Docker CLI was not found on the host.",
        "real_problem": not report.get("docker_cli"),
        "action": None if report.get("docker_cli") else "Install Docker Engine and the Compose plugin, then re-run ./mcp-lab install.",
    })
    if installation["state_root_owner"] == "container":
        findings.append({
            "check": "state_root_owner",
            "where": "host",
            "status": "ok",
            "detail": "The state root is owned by the container identity (65532), as the installer intends. Backup, restore and status delegate to the container, so no manual chown/chmod or env edit is needed.",
            "real_problem": False,
            "action": None,
        })
    probe_action = "Check Docker access and inspect docker compose ps for one running container per service."
    start_action = "Run ./mcp-lab start to start the deployment." if installed else "Run ./mcp-lab install to deploy."
    for name in ("mcp", "broker"):
        service = services[name]
        running = service["running"]
        health = service["health"]
        healthy = running and health == "healthy"
        problem = installed and (not running or health in {"unhealthy", "missing"})
        detail = f"The {name} service is running ({health})."
        if not running and health == "unknown":
            detail = f"Compose could not verify the {name} service state."
            action = probe_action
        elif not running:
            detail = f"The {name} service is not running."
            action = start_action
        elif not healthy:
            action = "Inspect ./mcp-lab logs if the service does not become healthy."
        else:
            action = None
        findings.append({
            "check": f"service_{name}",
            "where": "container",
            "status": "ok" if healthy else "warning",
            "detail": detail,
            "real_problem": problem,
            "action": action,
        })
    if core["status"] == "unreachable":
        mcp = services["mcp"]
        if mcp["running"]:
            action = "Inspect ./mcp-lab logs and re-run ./mcp-lab doctor."
        else:
            action = probe_action if mcp["health"] == "unknown" else start_action
        findings.append({
            "check": "core_reachability",
            "where": "container",
            "status": "warning",
            "detail": "Core reachability could not be verified.",
            "real_problem": installed,
            "action": action,
        })
    elif core["status"] == "degraded":
        findings.append({
            "check": "core_reachability",
            "where": "container",
            "status": "warning",
            "detail": "Core answered but its state is not ready.",
            "real_problem": True,
            "action": "Inspect ./mcp-lab logs and the state directory; restore a backup if the state is damaged.",
        })
    if components["source"] == "host":
        findings.append({
            "check": "developer_components",
            "where": "container",
            "status": "warning",
            "detail": components.get("note", "Container-side component state is unknown."),
            "real_problem": False,
            "action": "Restore Core reachability, then re-run status to read the container-side inventory.",
        })
    elif components["profile_status"] != "qualified":
        findings.append({
            "check": "developer_components",
            "where": "container",
            "status": "warning",
            "detail": f"The developer profile is {components['profile_status']!r} with integrity {components['integrity_status']!r}.",
            "real_problem": True,
            "action": "Run ./mcp-lab components health and reinstall or qualify any component that is not qualified.",
        })
    return findings


def doctor_report(project_root: Path) -> dict[str, Any]:
    """Full operator diagnostic: host indicators, build identity and explained findings."""
    from mcp_lab import deploy
    from mcp_lab.status import deployment_present, host_status_snapshot

    env = deploy.read_env(project_root)
    layered = host_status_snapshot(project_root, env=env)
    report: dict[str, Any] = dict(layered["host"])
    report.update(build_identity())
    report["deployment"] = {
        "present": deployment_present(project_root, env=env),
        "installation": layered["installation"],
        "services": layered["services"],
        "core": layered["core"],
        "mcp_connectivity": layered["mcp_connectivity"],
    }
    report["findings"] = _doctor_findings(layered, report)
    return report
