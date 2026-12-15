"""Lightweight status snapshot shared by the CLI and MCP server.

This module deliberately avoids importing the MCP SDK and Pydantic so ordinary
CLI commands do not pay server transport/schema initialization cost.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcp_lab import __version__


# Version 10 adds logical sessions, candidate inventory and paged integration previews.
MCP_INTERFACE_VERSION = 12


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
    """Build a lightweight status summary with real component digest verification."""
    import sqlite3

    from mcp_lab.artifacts import component_inventory, component_snapshot, developer_components_integrity
    from mcp_lab.build import stamp
    from mcp_lab.resources import RUN_MEMORY_BYTES, budget_slots, report
    from mcp_lab.state import _SCHEMA_VERSION, default_state_dir, registry_status_counts

    identity = stamp()
    root = current_project_root()
    try:
        components, integrity = component_snapshot(root)
        component_integrity_status = integrity["status"]
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        # Preserve independent degradation when either side of the report fails.
        try:
            components = component_inventory(root, verify_integrity=False)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            components = []
        try:
            component_integrity_status = developer_components_integrity(root)["status"]
        except Exception:
            component_integrity_status = "not_checked"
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
    """True when this invocation operates on a deployed stack's state root.

    Inside the Core container the state root is mounted but there is no
    checkout and no Docker socket, so the layered host view does not apply
    there; the runtime view is used instead. Detecting the container scope
    keeps ``mcp-lab status`` honest on the host and inside the container. A
    run pointed at a registry outside the deployment root is not a deployed
    stack, even when one happens to exist on the same host.
    """
    from mcp_lab import deploy
    from mcp_lab.infrastructure import _container_scope

    if _container_scope():
        return False
    deployment_root = deploy.state_root_from_env(project_root)
    if not deployment_root.exists():
        return False
    invocation = deploy.invocation_state_root(project_root).resolve()
    return invocation == deployment_root.resolve() or deployment_root.resolve() in invocation.parents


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
    count: int | None = None
    state_present: bool | None = None
    try:
        state_present = cbm.is_dir()
        if state_present and receipts.is_dir():
            count = sum(1 for child in receipts.iterdir() if child.is_file())
        else:
            count = 0
    except OSError:
        # Container-owned state may be unreadable by the host. Unknown is
        # not absent; keep any established presence and an unknown count.
        pass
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
