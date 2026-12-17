"""Non-mutating, bounded metadata preflight for registered workspaces."""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

from mcp_lab import spec_storage
from mcp_lab.state import default_state_dir, guarded_operation, resolve_workspace


def _probe_access(path: Path, *, directory: bool, write: bool) -> tuple[str, str]:
    """Collect advisory read and requested write readiness in one probe."""
    readable = "ready"
    try:
        info = path.lstat()
        expected = stat.S_ISDIR if directory else stat.S_ISREG
        if not expected(info.st_mode) or (not directory and info.st_nlink != 1):
            return "unsafe", "unsafe"
        mode = os.R_OK | (os.X_OK if directory else 0)
        if not os.access(path, mode):
            return "permission_denied", "permission_denied"
    except FileNotFoundError:
        readable = "missing"
    except PermissionError:
        readable = "permission_denied"
    except OSError:
        readable = "unavailable"
    if readable != "ready" or not write:
        return readable, readable
    try:
        if os.statvfs(path).f_flag & os.ST_RDONLY:
            return readable, "read_only"
        if not os.access(path, os.W_OK):
            return readable, "permission_denied"
    except FileNotFoundError:
        return readable, "missing"
    except PermissionError:
        return readable, "permission_denied"
    except OSError:
        return readable, "unavailable"
    return readable, "ready"


def _probe(path: Path, *, directory: bool, write: bool = False) -> str:
    """Inspect one known entry, never follow a link at that entry."""
    readable, writable = _probe_access(path, directory=directory, write=write)
    return writable if write else readable


def _gate(path: Path) -> str:
    value = _probe(path, directory=False, write=True)
    return _probe(path.parent, directory=True, write=True) if value == "missing" else value


def _aggregate(checks: dict[str, str]) -> str:
    # Never label incomplete or inaccessible metadata as ready.
    for value in ("unsafe", "permission_denied", "unavailable", "read_only", "missing"):
        if value in checks.values():
            return "incomplete" if value == "missing" else value
    return "ready"


def _beads(root: Path, workspace_id: str) -> dict[str, Any]:
    local = root / ".beads"
    local_status = _probe(local, directory=True)
    state = default_state_dir()
    # Do not call private_state_dir(): the preflight must not provision stores.
    # Check each known parent before descending, including the state root.
    parent_status = _probe(state, directory=True)
    parent = state / "beads"
    if parent_status == "ready":
        parent_status = _probe(parent, directory=True)
    external = parent / workspace_id
    external_status = (
        _probe(external, directory=True) if parent_status == "ready" else parent_status
    )
    if local_status != "missing":
        location, store, initial = "workspace", local, local_status
    else:
        location, store, initial = "external", external, external_status
    result: dict[str, Any] = {
        "location": location,
        "status": initial,
        "local": local_status,
        "external": external_status,
        "checks": {},
    }
    # Existing adapter chooses local first. Report ambiguity, never switch or
    # create a second database. When both stores are present, an unsafe or
    # inaccessible external entry must not be hidden by the valid local store.
    if local_status == "ready" and external_status != "missing":
        result["status"] = "conflict" if external_status == "ready" else external_status
        return result
    if initial != "ready":
        return result
    checks = {
        "config": _probe(store / "config.yaml", directory=False),
        # Embedded Dolt opens writable locks even for bd --readonly.
        "dolt": _probe(store / "embeddeddolt", directory=True, write=True),
        "workspace_gate": _gate(store.with_name(store.name + ".gate.lock")),
        "dolt_gate": _gate(store / "embeddeddolt.gate.lock"),
    }
    result["checks"] = checks
    result["status"] = _aggregate(checks)
    return result


def _openspec(root: Path) -> dict[str, Any]:
    store = root / "openspec"
    initial = _probe(store, directory=True)
    result: dict[str, Any] = {
        "status": initial, "readable": initial == "ready", "checks": {},
    }
    if initial != "ready":
        return result
    access = {
        name: _probe_access(store / name, directory=True, write=True)
        for name in ("changes", "specs")
    }
    # Missing optional native trees are distinguished from an initialized,
    # fully writable tree. Never follow a symlink or create a missing path.
    result["readable"] = all(read in ("ready", "missing") for read, _ in access.values())
    checks = {name: write for name, (_, write) in access.items()}
    result["checks"] = checks
    result["status"] = _aggregate(checks)
    return result


@guarded_operation
def status(workspace_id: str) -> dict[str, Any]:
    """Return advisory access status, not proof of native CLI acceptance."""
    workspace, root = resolve_workspace(workspace_id)
    try:
        home = spec_storage.select(workspace.id, root)
    except spec_storage.StorageError as exc:
        spec = {"location": "unknown", "status": exc.status, "readable": False, "checks": {}}
    else:
        spec = _openspec(home or root)
        spec["location"] = "workspace" if home == root else "external"
    return {
        "workspace_id": workspace.id,
        "beads": _beads(root, workspace.id),
        "openspec": spec,
    }
