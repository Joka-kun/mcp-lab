"""Lightweight status snapshot shared by the CLI and MCP server.

This module deliberately avoids importing the MCP SDK and Pydantic so ordinary
CLI commands do not pay server transport/schema initialization cost.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcp_lab import __version__


# Version of the MCP tool contract. Version 9 adds confirmed local Git branch publication to the
# autonomous Beads/OpenSpec/Superpowers, workspace, profile-bound execution and review workflow.
MCP_INTERFACE_VERSION = 9


def current_project_root() -> Path:
    return Path(os.environ.get("MCP_LAB_ROOT", Path.cwd())).expanduser()


def _developer_profile_status(components: list[dict[str, Any]], integrity_status: str) -> str:
    """Report Developer Profile readiness for the four-component ecosystem.

    Binary components must be installed and qualified. The agent-side
    Superpowers component ships vendored skills instead of a binary, so it
    counts through its qualification alone and its pinned skills are covered
    by the integrity aggregate; its ``installed`` flag stays False by design.
    Qualification and integrity remain independent characteristics: a real
    integrity violation, or an integrity state that cannot be verified, never
    reports the profile as ready.
    """
    if not components:
        return "pending"
    binary = [item for item in components if item.get("installation_model") != "agent-side"]
    agent_side = [item for item in components if item.get("installation_model") == "agent-side"]
    ready = (
        all(item["installed"] and item["qualification"] == "qualified" for item in binary)
        and all(item["qualification"] == "qualified" for item in agent_side)
        and integrity_status == "verified"
    )
    if ready:
        return "qualified"
    if any(
        item["installed"] or item["qualification"] in {"partial", "qualified"}
        for item in components
    ):
        return "partial"
    return "pending"


def lab_status_snapshot() -> dict[str, Any]:
    """Build a lightweight status summary without claiming binary digest verification."""
    import sqlite3

    from mcp_lab.artifacts import component_inventory, developer_components_integrity
    from mcp_lab.build import stamp
    from mcp_lab.resources import RUN_MEMORY_BYTES, budget_slots, report
    from mcp_lab.state import _SCHEMA_VERSION, default_state_dir, registry_status_counts

    identity = stamp()
    try:
        components = component_inventory(current_project_root(), verify_integrity=False)
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        # A state or lock problem must not crash the whole status; degrade to
        # an empty inventory so the profile reports pending instead.
        components = []
    qualified = sum(item["qualification"] == "qualified" for item in components)
    installed = sum(item["installed"] for item in components)
    agent_side = sum(item["installation_model"] == "agent-side" for item in components)
    queued: int | None = None
    running: int | None = None
    try:
        workspace_count, queued, running = registry_status_counts()
        state_status = "ready"
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        workspace_count = 0
        state_status = "unavailable"
    try:
        host_capacity = budget_slots(report(default_state_dir()), RUN_MEMORY_BYTES)
    except (OSError, ValueError):
        host_capacity = 1
    # Broker capacity is advisory: query it lazily so CLI startup does not pay
    # the cost when the broker is not configured or unreachable.
    broker_capacity: dict[str, Any] | None = None
    worker_capacity = host_capacity
    try:
        from mcp_lab.broker import advisory_capacity

        broker_capacity, worker_capacity = advisory_capacity(host_capacity)
    except (OSError, ValueError, ImportError):
        pass
    # Aggregate the real component integrity states; fail closed to not_checked
    # only when the check itself cannot run. The digest caches keep this cheap.
    try:
        component_integrity_status = developer_components_integrity(current_project_root())["status"]
    except Exception:
        component_integrity_status = "not_checked"

    return {
        "product": "MCP Lab",
        "version": __version__,
        "core_status": "ready",
        "state_status": state_status,
        "product_stage": "foundation",
        "developer_profile_status": _developer_profile_status(components, component_integrity_status),
        "developer_component_count": len(components),
        "installed_developer_component_count": installed,
        "component_integrity_status": component_integrity_status,
        "agent_side_developer_component_count": agent_side,
        "qualified_developer_component_count": qualified,
        "registered_workspace_count": workspace_count,
        "schema_version": _SCHEMA_VERSION,
        "mcp_interface_version": MCP_INTERFACE_VERSION,
        "build_git_sha": identity["git_sha"],
        "workflow_queued_runs": queued,
        "workflow_running_runs": running,
        "worker_capacity": worker_capacity,
        "host_resource_slots": host_capacity,
        "broker_capacity": broker_capacity,
        "effective_worker_capacity": worker_capacity,
    }


def deployment_present(project_root: Path) -> bool:
    """True when a Compose deployment state root exists for this checkout.

    Inside the Core container the state root is mounted but there is no
    checkout and no Docker socket, so the layered host view does not apply
    there; the runtime view is used instead. Detecting the container scope
    keeps ``mcp-lab status`` honest on the host and inside the container.
    """
    from mcp_lab import deploy
    from mcp_lab.infrastructure import _container_scope

    if _container_scope():
        return False
    return deploy.state_root_from_env(project_root).exists()


def _probe_core(project_root: Path, *, running: bool | None = None) -> dict[str, Any] | None:
    """Return the live Core status snapshot, or None when Core is unreachable."""
    import json
    from mcp_lab import deploy
    if running is None:
        running = deploy.service_running(project_root, "mcp")
    if not running:
        return None
    result = deploy.compose(
        project_root, "exec", "-T", "mcp", "mcp-lab", "status", timeout=60, check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        snapshot = json.loads(result.stdout)
    except ValueError:
        return None
    return snapshot if isinstance(snapshot, dict) else None


def _codebase_memory_summary(state_root: Path) -> dict[str, Any]:
    cbm = state_root / "codebase-memory"
    receipts = cbm / "receipts"
    count = 0
    state_present = False
    try:
        state_present = cbm.is_dir()
        if receipts.is_dir():
            count = sum(1 for child in receipts.iterdir() if child.is_file())
    except OSError:
        # The deployment state root can be container-owned (65532, mode 2710)
        # and unreadable by the host user; Path.is_dir re-raises PermissionError
        # (it only swallows not-found errors), so report CBM as absent rather
        # than failing the whole host status.
        state_present = False
        count = 0
    return {"state_present": state_present, "receipt_count": count}


def host_status_snapshot(project_root: Path) -> dict[str, Any]:
    """Layered host view: host environment, container runtime, components.

    The three layers are kept separate so a missing host binary is never
    reported as a missing container component. Core and Broker reachability are
    probed honestly; an unreachable Core reports ``unreachable``, never healthy.
    """
    from mcp_lab import deploy
    from mcp_lab.diagnostics import host_snapshot

    state_root = deploy.state_root_from_env(project_root)
    env = deploy.read_env(project_root)
    mcp_running = deploy.service_running(project_root, "mcp")
    broker_running = deploy.service_running(project_root, "broker")
    core = _probe_core(project_root, running=mcp_running)
    snapshot: dict[str, Any] = {
        "product": "MCP Lab",
        "version": __version__,
        "installation": {
            "status": "installed" if state_root.exists() else "not-installed",
            "state_root": str(state_root),
            "image": env.get("MCP_LAB_IMAGE", deploy.DEFAULT_IMAGE),
            "state_root_owner": "container" if deploy.container_owned_state(project_root) else "host",
        },
        "host": host_snapshot(),
        "services": {
            "mcp": {
                "running": mcp_running,
                "health": deploy.container_health(project_root, "mcp") if mcp_running else "missing",
            },
            "broker": {
                "running": broker_running,
                "health": deploy.container_health(project_root, "broker") if broker_running else "missing",
            },
        },
        "codebase_memory": _codebase_memory_summary(state_root),
    }
    if core is not None:
        snapshot["core"] = {
            "status": "healthy" if core.get("state_status") == "ready" else "degraded",
            "state_status": core.get("state_status"),
            "registered_workspace_count": core.get("registered_workspace_count"),
            "workflow_queued_runs": core.get("workflow_queued_runs"),
            "workflow_running_runs": core.get("workflow_running_runs"),
        }
        snapshot["mcp_connectivity"] = "connected"
        snapshot["developer_components"] = {
            "source": "container",
            "profile_status": core.get("developer_profile_status"),
            "integrity_status": core.get("component_integrity_status"),
            "component_count": core.get("developer_component_count"),
            "installed_count": core.get("installed_developer_component_count"),
            "qualified_count": core.get("qualified_developer_component_count"),
            "agent_side_count": core.get("agent_side_developer_component_count"),
        }
    else:
        snapshot["core"] = {"status": "unreachable"}
        snapshot["mcp_connectivity"] = "unreachable"
        snapshot["developer_components"] = {
            "source": "host",
            "profile_status": "unknown",
            "integrity_status": "not_checked",
            "note": "Core is unreachable; container-side component state is unknown",
        }
    return snapshot
