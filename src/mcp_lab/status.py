"""Lightweight status snapshot shared by the CLI and MCP server.

This module deliberately avoids importing the MCP SDK and Pydantic so ordinary
CLI commands do not pay server transport/schema initialization cost.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from mcp_lab import __version__
from mcp_lab.artifacts import component_inventory
from mcp_lab.state import list_workspaces


def current_project_root() -> Path:
    return Path(os.environ.get("MCP_LAB_ROOT", Path.cwd())).expanduser()


def lab_status_snapshot() -> dict[str, Any]:
    """Build the fast, non-hashing Core, local-state and Developer status snapshot."""
    components = component_inventory(current_project_root(), verify_integrity=False)
    qualified = sum(item["qualification"] == "qualified" for item in components)
    installed = sum(item["installed"] for item in components)
    agent_side = sum(item["installation_model"] == "agent-side" for item in components)
    try:
        workspace_count = len(list_workspaces())
        state_status = "ready"
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        workspace_count = 0
        state_status = "unavailable"

    return {
        "product": "MCP Lab",
        "version": __version__,
        "core_status": "ready",
        "state_status": state_status,
        "product_stage": "foundation",
        "developer_profile_status": "pending" if qualified != len(components) else "qualified",
        "developer_component_count": len(components),
        "installed_developer_component_count": installed,
        "agent_side_developer_component_count": agent_side,
        "qualified_developer_component_count": qualified,
        "component_integrity_status": "not_checked",
        "component_integrity_status": "not_checked",
        "registered_workspace_count": workspace_count,
    }
