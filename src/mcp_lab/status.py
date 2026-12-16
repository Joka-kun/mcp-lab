"""Lightweight status snapshot shared by the CLI and MCP server.

This module deliberately avoids importing the MCP SDK and Pydantic so ordinary
CLI commands do not pay server transport/schema initialization cost.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from mcp_lab import __version__


# Version 15 adds stale candidate preflight and explicit same-Bead rebasing.
MCP_INTERFACE_VERSION = 15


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


def active_deployment_env(project_root: Path, *, env: dict[str, str] | None = None) -> dict[str, str] | None:
    """Return this host deployment's settings, or None for the runtime view.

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
        return None
    if env is None:
        env = deploy.read_env(project_root)
    deployment_root = deploy.state_root_from_env(project_root, env=env)
    if not deployment_root.exists():
        return None
    invocation = deploy.invocation_state_root(project_root, deployment_root=deployment_root)
    if invocation == deployment_root or invocation.resolve().is_relative_to(deployment_root.resolve()):
        return env
    return None


def deployment_present(project_root: Path, *, env: dict[str, str] | None = None) -> bool:
    return active_deployment_env(project_root, env=env) is not None


def _compose_probe(project_root: Path, *args: str) -> str | None:
    """Only diagnostics tolerate failed probes. Empty success is distinct from failure."""
    from mcp_lab import deploy
    from mcp_lab._process import ProcessRunnerError

    try:
        result = deploy.compose(project_root, *args, timeout=60, check=False)
    except (OSError, ProcessRunnerError):
        return None
    if result.returncode or result.stdout_truncated:
        return None
    return result.stdout.strip()


def _service_snapshot(project_root: Path, *, docker_cli: bool) -> dict[str, dict[str, Any]]:
    """Read both singleton services once, without caching or mixing container IDs."""
    names = ("mcp", "broker")
    unknown = {name: {"running": False, "health": "unknown"} for name in names}
    if not docker_cli:
        return unknown
    output = _compose_probe(project_root, "ps", "--format", "json", *names)
    if output is None:
        return unknown
    try:
        # Compose emits JSON Lines; older versions emitted a JSON array.
        if output.startswith("["):
            rows = json.loads(output)
        else:
            rows = [json.loads(line) for line in output.split("\n") if line.strip()]
    except (ValueError, RecursionError):
        return unknown

    services = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("Service") not in names:
            return unknown
        name = row["Service"]
        state = row.get("State")
        if name in services:
            # A second replica makes the target of compose exec ambiguous.
            services[name] = unknown[name]
        elif state == "running":
            health = row.get("Health")
            services[name] = {
                "running": True,
                "health": health if health in ("healthy", "unhealthy", "starting") else "unknown",
            }
        elif state in ("exited", "created", "dead"):
            services[name] = {"running": False, "health": "missing"}
        else:
            # Paused, restarting or unrecognized containers cannot confirm readiness.
            services[name] = unknown[name]
    for name in names:
        services.setdefault(name, {"running": False, "health": "missing"})
    return services


def _probe_core(project_root: Path) -> dict[str, Any] | None:
    """Return the live Core status snapshot, or None when Core is unreachable."""
    output = _compose_probe(project_root, "exec", "-T", "mcp", "mcp-lab", "status")
    if not output:
        return None
    try:
        snapshot = json.loads(output)
    except (ValueError, RecursionError):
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
            # Use directory entry types when available. Keep Path's handling
            # of broken/looping links and listable but unsearchable directories.
            searchable = os.access(receipts, os.X_OK)
            with os.scandir(receipts) as entries:
                count = sum(
                    entry.is_file() if searchable and not entry.is_symlink() else Path(entry).is_file()
                    for entry in entries
                )
        else:
            count = 0
    except OSError:
        # Container-owned state may be unreadable by the host. Unknown is
        # not absent; keep any established presence and an unknown count.
        pass
    return {"state_present": state_present, "receipt_count": count}


def host_status_snapshot(project_root: Path, *, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Layered host view: host environment, container runtime, components.

    The three layers are kept separate so a missing host binary is never
    reported as a missing container component. Core and Broker reachability are
    probed honestly; an unreachable Core reports ``unreachable``, never healthy.
    """
    from mcp_lab import deploy
    from mcp_lab.diagnostics import host_snapshot

    if env is None:
        env = deploy.read_env(project_root)
    state_root = deploy.state_root_from_env(project_root, env=env)
    # Match the operator PATH used by deploy.compose, not the isolated MCP adapter.
    host = host_snapshot(docker_path=None)
    services = _service_snapshot(project_root, docker_cli=host.get("docker_cli", False))
    core = _probe_core(project_root) if services["mcp"]["running"] else None
    snapshot: dict[str, Any] = {
        "product": "MCP Lab",
        "version": __version__,
        "installation": {
            "status": "installed" if state_root.exists() else "not-installed",
            "state_root": str(state_root),
            "image": env.get("MCP_LAB_IMAGE", deploy.DEFAULT_IMAGE),
            "state_root_owner": "container" if deploy.container_owned_state(project_root, state_dir=state_root) else "host",
        },
        "host": host,
        "services": services,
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
