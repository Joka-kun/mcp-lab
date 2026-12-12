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
    components = component_inventory(current_project_root(), verify_integrity=False)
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
