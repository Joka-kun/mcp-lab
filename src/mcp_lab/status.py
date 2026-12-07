"""Lightweight status snapshot shared by the CLI and MCP server.

This module deliberately avoids importing the MCP SDK and Pydantic so ordinary
CLI commands do not pay server transport/schema initialization cost.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcp_lab import __version__


# Version of the MCP tool interface contract; bump when tool signatures or
# their typed results change in a way clients must account for. Version 4:
# lab_status now includes broker-aware capacity fields (broker_capacity,
# effective_worker_capacity) alongside the legacy worker_capacity.
MCP_INTERFACE_VERSION = 4


def current_project_root() -> Path:
    return Path(os.environ.get("MCP_LAB_ROOT", Path.cwd())).expanduser()


def _developer_profile_status(components: list[dict[str, Any]]) -> str:
    """Report profile readiness only when every required component is usable."""
    if components and all(
        item["installed"] and item["qualification"] == "qualified"
        for item in components
    ):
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

    from mcp_lab.artifacts import component_inventory
    from mcp_lab.build import stamp
    from mcp_lab.resources import RUN_MEMORY_BYTES, budget_slots, report
    from mcp_lab.state import _SCHEMA_VERSION, count_workspaces, count_workflow_runs, default_state_dir

    identity = stamp()
    components = component_inventory(current_project_root(), verify_integrity=False)
    qualified = sum(item["qualification"] == "qualified" for item in components)
    installed = sum(item["installed"] for item in components)
    agent_side = sum(item["installation_model"] == "agent-side" for item in components)
    queued: int | None = None
    running: int | None = None
    try:
        workspace_count = count_workspaces()
        queued, running = count_workflow_runs()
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
    broker_effective: int | None = None
    try:
        from mcp_lab.broker import query_broker_capacity

        broker_capacity = query_broker_capacity(timeout=3.0)
        if broker_capacity is not None:
            broker_effective = broker_capacity.get("effective_worker_slots")
    except (OSError, ValueError, ImportError):
        pass
    # Effective capacity is the minimum of host and broker constraints. When
    # the broker is unavailable, fall back to host capacity alone (the broker
    # remains the final admission authority at dispatch time).
    if broker_effective is not None:
        worker_capacity = min(host_capacity, broker_effective)
    else:
        worker_capacity = host_capacity

    return {
        "product": "MCP Lab",
        "version": __version__,
        "core_status": "ready",
        "state_status": state_status,
        "product_stage": "foundation",
        "developer_profile_status": _developer_profile_status(components),
        "developer_component_count": len(components),
        "installed_developer_component_count": installed,
        "component_integrity_status": "not_checked",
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
