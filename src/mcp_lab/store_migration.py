"""Relocate workspace-local Beads and OpenSpec data into MCP Lab private storage.

The legacy layout keeps ``<workspace>/.beads`` and ``<workspace>/openspec`` next to
the sources. Private storage keys both by workspace UUID, so a moved or renamed
directory never loses its tasks and requirements. Migration is previewed, confirmed
and reversible: the original directories are renamed aside inside the workspace
(never deleted), the private copies are verified before the registry binding
changes, and the receipt records the binding so rollback restores the exact
workspace identity. A completed migration rolls back only while both the private
copy and the quarantined original are still byte-identical to their recorded
digests.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from contextlib import ExitStack, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp_lab.state import (
    _assert_owned_private, _database, _workspace_unregister_preview,
    guarded_operation, maintenance_lock, private_state_dir, resolve_workspace,
)

RECEIPT_DIRNAME = "migrated"
RECEIPT_SCHEMA = 1
_BEADS_KIND = "beads"
_SPECS_KIND = "specs"
_QUARANTINE_SUFFIX = ".migrated"
_SHA = re.compile(r"[0-9a-f]{64}")


class MigrationError(ValueError):
    """A migration or rollback was refused before changing any data."""


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _tree_digest(root: Path) -> str:
    """Digest every regular file under ``root`` together with its relative path."""
    from mcp_lab.backup import _inventory

    records = _inventory(root, owner_only=False)
    signature = "\n".join(f"{path}\t{digest}" for path, digest in sorted(records.items()))
    return hashlib.sha256(signature.encode()).hexdigest()


def _regular_directory(path: Path, label: str) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        raise MigrationError(f"{label} is not a real directory")
    if info.st_uid != os.getuid():
        raise MigrationError(f"{label} is not owned by the current user")
    return True


def _reject_active_work(db: sqlite3.Connection, workspace_id: str) -> sqlite3.Row:
    row = db.execute(
        "SELECT id, name, root_path FROM workspaces WHERE id=?", (workspace_id,),
    ).fetchone()
    if row is None:
        raise MigrationError("a registered workspace ID is required")
    preview = _workspace_unregister_preview(db, row)
    if preview.queued_workflows or preview.running_workflows or preview.awaiting_candidate_workflows:
        raise MigrationError("workspace has active workflows")
    return row


def _plan(db: sqlite3.Connection, workspace_id: str) -> dict[str, Any]:
    from mcp_lab import spec_storage
    from mcp_lab.beads import _external_store_is_valid

    row = _reject_active_work(db, workspace_id)
    _, root = resolve_workspace(workspace_id)
    state = private_state_dir()
    if state.resolve(strict=False).is_relative_to(root) or root.is_relative_to(state):
        raise MigrationError("workspace and private state must not overlap")

    legacy_beads = root / ".beads"
    legacy_specs = root / "openspec"
    beads_exists = _regular_directory(legacy_beads, "the workspace .beads path")
    specs_exists = _regular_directory(legacy_specs, "the workspace openspec path")
    if not beads_exists and not specs_exists:
        raise MigrationError("nothing to migrate: no workspace-local Beads or OpenSpec tree")

    target_beads = state / "beads" / workspace_id
    target_specs = state / "specs" / workspace_id
    if os.path.lexists(target_beads) and beads_exists:
        raise MigrationError("both workspace-local and external Beads stores exist")
    if os.path.lexists(target_specs) and specs_exists:
        raise MigrationError("both workspace-local and private OpenSpec trees exist")
    if beads_exists and not _external_store_is_valid(legacy_beads):
        raise MigrationError("the workspace-local .beads tree is not a valid Beads store")

    kinds: list[dict[str, Any]] = []
    if beads_exists:
        kinds.append({
            "kind": _BEADS_KIND, "source": str(legacy_beads),
            "target": str(target_beads), "digest": _tree_digest(legacy_beads),
        })
    if specs_exists:
        from mcp_lab.spec_storage import StorageError
        try:
            tracked = spec_storage.select(workspace_id, root) == root
        except StorageError as exc:
            raise MigrationError(f"OpenSpec storage is {exc.status} for this workspace") from exc
        kinds.append({
            "kind": _SPECS_KIND, "source": str(legacy_specs),
            "target": str(target_specs), "digest": _tree_digest(legacy_specs),
            "tracked": tracked,
        })
    plan: dict[str, Any] = {
        "workspace_id": workspace_id, "name": row["name"], "path": str(root),
        "kinds": kinds, "state_dir": str(state), "status": "previewed",
    }
    signature = json.dumps([plan, row["name"], root.lstat().st_dev, root.lstat().st_ino], sort_keys=True)
    plan["preview_sha256"] = hashlib.sha256(signature.encode()).hexdigest()
    return plan


def preview(workspace_id: str) -> dict[str, Any]:
    """Describe the exact relocation without touching any directory."""
    with _database() as db:
        db.execute("BEGIN")
        return _plan(db, workspace_id)


@guarded_operation
def receipt(workspace_id: str) -> dict[str, Any] | None:
    """The recorded migration receipt, if one exists."""
    path = _receipt_path(workspace_id)
    if not path.is_file():
        return None
    _assert_owned_private(path, directory=False)
    recorded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(recorded, dict) or recorded.get("schema") != RECEIPT_SCHEMA:
        raise MigrationError("unsupported migration receipt schema")
    return recorded


def _receipt_path(workspace_id: str) -> Path:
    from mcp_lab.beads import _WORKSPACE_ID

    if not isinstance(workspace_id, str) or not _WORKSPACE_ID.fullmatch(workspace_id):
        raise MigrationError("a canonical registered workspace ID is required")
    return private_state_dir() / RECEIPT_DIRNAME / workspace_id / "receipt.json"


def _staged_parent(workspace_id: str) -> Path:
    parent = private_state_dir() / RECEIPT_DIRNAME
    if parent.exists() or parent.is_symlink():
        _assert_owned_private(parent, directory=True)
    else:
        parent.mkdir(mode=0o700)
    return parent


def _harden(root: Path) -> None:
    """Make a staged copy owner-only; symlinks keep their own mode."""
    os.chmod(root, 0o700)
    for path in root.rglob("*"):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            continue
        os.chmod(path, 0o700 if stat.S_ISDIR(info.st_mode) else 0o600)


def _stage(workspace_id: str, plan: dict[str, Any]) -> Path:
    """Copy each legacy tree into private scratch and verify it is self-consistent."""
    from mcp_lab import spec_storage
    from mcp_lab.beads import _external_store_is_valid

    stage = Path(tempfile.mkdtemp(dir=_staged_parent(workspace_id), prefix=f"{workspace_id}-"))
    os.chmod(stage, 0o700)
    try:
        for kind in plan["kinds"]:
            source = Path(kind["source"])
            incoming = stage / kind["kind"]
            if kind["kind"] == _BEADS_KIND:
                shutil.copytree(source, incoming, symlinks=True)
                payload = incoming
                if not _external_store_is_valid(payload):
                    raise MigrationError("staged Beads store is not a valid embedded store")
            else:
                # The private store holds openspec/ inside <state>/specs/<id>, the layout select() reads.
                incoming.mkdir(mode=0o700)
                shutil.copytree(source, incoming / "openspec", symlinks=True)
                payload = incoming / "openspec"
                spec_storage.scaffold(incoming)
                spec_storage.snapshot(incoming, initialize=True)
            _harden(payload)
            if _tree_digest(payload) != kind["digest"]:
                raise MigrationError(f"{kind['kind']} changed while staging")
    except BaseException as exc:
        # Nothing staged may survive a failed staging: it would compete with the
        # still-present workspace-local tree.
        _remove(stage)
        if isinstance(exc, MigrationError):
            raise
        raise MigrationError(f"workspace migration failed: {exc}") from exc
    return stage


def _quarantine(root: Path, name: str) -> Path:
    target = root / name
    if os.path.lexists(target):
        raise MigrationError("a quarantined directory with this name already exists")
    return target


def _marker_present(workspace_id: str) -> bool:
    """True only when the ready marker is one MCP Lab itself would accept."""
    from mcp_lab.beads import _external_store_is_ready_marker_valid

    return _external_store_is_ready_marker_valid(workspace_id)


def _state_marker(workspace_id: str) -> Path:
    from mcp_lab.beads import _external_store_ready_marker

    return _external_store_ready_marker(workspace_id)


def _binding_snapshot(db: sqlite3.Connection, workspace_id: str) -> dict[str, Any]:
    """The workspace's registry binding before migration, so a failure can restore it."""
    row = db.execute(
        "SELECT private_specs, git_anchor FROM workspace_bindings WHERE workspace_id=?", (workspace_id,),
    ).fetchone()
    if row is None:
        return {"exists": False, "private_specs": 0, "git_anchor": None}
    return {"exists": True, "private_specs": int(row["private_specs"]), "git_anchor": row["git_anchor"]}


def _restore_binding(workspace_id: str, recorded: dict[str, Any] | None) -> None:
    """Write back the binding captured before migration, or drop the private-specs claim."""
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        if recorded is None:
            row = db.execute(
                "SELECT git_anchor FROM workspace_bindings WHERE workspace_id=?", (workspace_id,),
            ).fetchone()
            if row is None:
                db.execute("DELETE FROM workspace_bindings WHERE workspace_id=?", (workspace_id,))
            else:
                db.execute("UPDATE workspace_bindings SET private_specs=0 WHERE workspace_id=?", (workspace_id,))
        elif not recorded["exists"]:
            db.execute("DELETE FROM workspace_bindings WHERE workspace_id=?", (workspace_id,))
        else:
            db.execute(
                "UPDATE workspace_bindings SET private_specs=?, git_anchor=? WHERE workspace_id=?",
                (recorded["private_specs"], recorded["git_anchor"], workspace_id),
            )
        db.commit()


def _write_receipt(workspace_id: str, recorded: dict[str, Any]) -> Path:
    """Record the receipt atomically, reusing an already-present private directory.

    A rollback deletes the receipt file and a crashed run may leave its directory
    behind, so the parent must be accepted when it exists rather than refused. It
    still has to be a real, owner-only directory owned by this user.
    """
    path = _receipt_path(workspace_id)
    parent = path.parent
    if parent.exists() or parent.is_symlink():
        _assert_owned_private(parent, directory=True)
    else:
        parent.mkdir(mode=0o700)
    if path.exists() or path.is_symlink():
        _assert_owned_private(path, directory=False)
    handle, staged = tempfile.mkstemp(dir=parent, prefix="receipt-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(recorded, indent=2) + "\n")
        os.replace(staged, path)
    except OSError as exc:
        Path(staged).unlink(missing_ok=True)
        raise MigrationError(f"the migration receipt could not be written: {exc}") from exc
    return path


def _apply_locked(stage: Path, plan: dict[str, Any]) -> dict[str, Any]:
    from mcp_lab import spec_storage
    from mcp_lab.beads import (
        _MIGRATED_LOCAL_STORE,
        _external_store_is_valid,
        _write_external_store_ready_marker,
        workspace_store_path,
    )

    workspace_id = plan["workspace_id"]
    root = Path(plan["path"])
    state = Path(plan["state_dir"])
    stamp = _utc_stamp()
    kinds: dict[str, dict[str, str]] = {}
    marker_added = False

    # Validate against the registry, then release the transaction: publish() opens
    # its own, and holding one across it would deadlock SQLite. The exclusive
    # maintenance and workspace-store locks still exclude every other writer.
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        _reject_active_work(db, workspace_id)
        binding = _binding_snapshot(db, workspace_id)
        db.commit()
    for kind in plan["kinds"]:
        # Re-verify the plan under the exclusive barrier before the first rename.
        if _tree_digest(Path(kind["source"])) != kind["digest"]:
            raise MigrationError(f"{kind['kind']} changed after preview")

    with ExitStack() as undo:
        try:
            for kind in plan["kinds"]:
                source = Path(kind["source"])
                incoming = stage / kind["kind"]
                if kind["kind"] == _BEADS_KIND:
                    stores = state / "beads"
                    if stores.exists() or stores.is_symlink():
                        _assert_owned_private(stores, directory=True)
                    else:
                        stores.mkdir(mode=0o700)
                    target = stores / workspace_id
                    if os.path.lexists(target):
                        raise MigrationError("external Beads store appeared during migration")
                    moved = _quarantine(root, _MIGRATED_LOCAL_STORE)
                    source.rename(moved)
                    undo.callback(moved.rename, source)
                    incoming.rename(target)
                    undo.callback(_remove, target)
                    if not _external_store_is_valid(target):
                        raise MigrationError("migrated Beads store failed validation")
                    if not _marker_present(workspace_id):
                        _write_external_store_ready_marker(workspace_id)
                        marker_added = True
                        undo.callback(lambda: _state_marker(workspace_id).unlink(missing_ok=True))
                    if workspace_store_path(workspace_id) != target:
                        raise MigrationError("migrated Beads store is not selected by workspace ID")
                    kinds[_BEADS_KIND] = {
                        "target": str(target), "quarantine": str(moved),
                        "digest": _tree_digest(target), "snapshot": kind["digest"],
                    }
                else:
                    specs = state / "specs"
                    if specs.exists() or specs.is_symlink():
                        _assert_owned_private(specs, directory=True)
                    else:
                        specs.mkdir(mode=0o700)
                    moved = _quarantine(root, f"openspec{_QUARANTINE_SUFFIX}-{stamp}")
                    source.rename(moved)
                    undo.callback(moved.rename, source)
                    published = spec_storage.publish(workspace_id, root, incoming)
                    undo.callback(_remove, published)
                    undo.callback(_restore_binding, workspace_id, binding)
                    if spec_storage.select(workspace_id, root) != published:
                        raise MigrationError("migrated OpenSpec tree is not selected by workspace ID")
                    kinds[_SPECS_KIND] = {
                        "target": str(published), "quarantine": str(moved),
                        "digest": _tree_digest(published), "snapshot": kind["digest"],
                    }
            # The receipt is recorded inside the same barrier as the renames: if it
            # cannot be written, every move is undone, so a workspace never ends up
            # relocated without a receipt that rollback can act on.
            recorded_receipt = {
                "schema": RECEIPT_SCHEMA, "workspace_id": workspace_id,
                "name": plan["name"], "path": str(root), "created_at": stamp,
                "preview_sha256": plan["preview_sha256"], "kinds": kinds, "binding": binding,
                "marker_added": marker_added,
            }
            path = _write_receipt(workspace_id, recorded_receipt)
        except (OSError, ValueError, sqlite3.Error) as exc:
            if marker_added:
                _state_marker(workspace_id).unlink(missing_ok=True)
            _remove(stage)
            raise MigrationError(f"workspace migration failed: {exc}") from exc
        # Every move is durable and the receipt is recorded: nothing may undo it.
        undo.pop_all()

    _remove(stage)
    return {**plan, "status": "migrated", "kinds": kinds, "receipt": str(path)}


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _source_name(kind: str) -> str:
    return ".beads" if kind == _BEADS_KIND else "openspec"


def migrate(
    workspace_id: str, preview_sha256: str, *, confirm: bool = False,
) -> dict[str, Any]:
    """Move the previewed legacy trees into private storage, keeping the originals."""
    if confirm is not True:
        raise MigrationError("workspace migration requires explicit confirmation")
    if not isinstance(preview_sha256, str) or not _SHA.fullmatch(preview_sha256):
        raise MigrationError("a preview digest from workspace_store_migration_preview is required")
    with maintenance_lock(exclusive=True), _workspace_store_lock(workspace_id, exclusive=True):
        with _database() as db:
            db.execute("BEGIN")
            plan = _plan(db, workspace_id)
        if preview_sha256 != plan["preview_sha256"]:
            raise MigrationError("stale migration preview; preview the workspace again")
        if receipt(workspace_id) is not None:
            raise MigrationError("this workspace already has a recorded migration")
        stage = _stage(workspace_id, plan)
        return _apply_locked(stage, plan)


def rollback(workspace_id: str, *, confirm: bool = False) -> dict[str, Any]:
    """Undo a recorded migration while both copies are still unchanged.

    The quarantined originals move back to their workspace paths and the private
    copies are removed, so neither layout can compete for one workspace. A private
    copy or a quarantine that changed after migration blocks the rollback instead
    of silently discarding work recorded in it.
    """
    if confirm is not True:
        raise MigrationError("migration rollback requires explicit confirmation")
    with maintenance_lock(exclusive=True) as state, _workspace_store_lock(workspace_id, exclusive=True):
        recorded = receipt(workspace_id)
        if recorded is None:
            raise MigrationError("this workspace has no recorded migration")
        _, root = resolve_workspace(workspace_id)
        if Path(recorded["path"]) != root:
            raise MigrationError("the workspace path changed since the migration")
        kinds = recorded["kinds"]
        if not isinstance(kinds, dict) or not kinds:
            raise MigrationError("the migration receipt lists no relocated trees")
        if not kinds.keys() <= {_BEADS_KIND, _SPECS_KIND}:
            raise MigrationError("the migration receipt lists an unknown tree")
        with _database() as db:
            db.execute("BEGIN")
            _reject_active_work(db, workspace_id)
        restored: dict[str, str] = {}
        receipt_path = _receipt_path(workspace_id)
        with ExitStack() as undo:
            # Everything before the binding commit must be reversible, including
            # retiring the first store when the second one cannot be moved.
            parent = _staged_parent(workspace_id)
            retired = Path(tempfile.mkdtemp(dir=parent, prefix=f"{workspace_id}-rollback-"))
            undo.callback(retired.rmdir)

            def move(old: Path, new: Path) -> None:
                old.rename(new)
                undo.callback(new.rename, old)

            for kind, entry in kinds.items():
                target = Path(entry["target"])
                quarantine = Path(entry["quarantine"])
                source = root / _source_name(kind)
                if target != state / kind / workspace_id:
                    raise MigrationError("the private store path changed since the migration")
                if not quarantine.is_absolute() or not quarantine.is_relative_to(root):
                    raise MigrationError("quarantine is outside the workspace")
                if os.path.lexists(source):
                    raise MigrationError("the original directory already exists; inspect both paths")
                if not _regular_directory(quarantine, "the quarantined directory"):
                    raise MigrationError("the quarantined directory is missing")
                if _tree_digest(target) != entry["digest"]:
                    raise MigrationError(
                        f"{kind} changed after migration; export the private store before rolling back"
                    )
                if _tree_digest(quarantine) != entry["snapshot"]:
                    raise MigrationError(f"{kind} quarantine changed after migration; inspect both paths")
                move(quarantine, source)
                move(target, retired / kind)
                restored[kind] = str(source)
            marker = _state_marker(workspace_id)
            if recorded.get("marker_added") and os.path.lexists(marker):
                move(marker, retired / "ready")
            move(receipt_path, retired / "receipt.json")
            # A Beads-only migration never changed the binding. OpenSpec may
            # have acquired its own private store in the meantime.
            if _SPECS_KIND in kinds:
                _restore_binding(workspace_id, recorded.get("binding"))
            undo.pop_all()
        # A cleanup error must never send the originals back into quarantine.
        with suppress(OSError):
            receipt_path.parent.rmdir()  # Leave unrelated files alone.
        result = {"status": "rolled back", "workspace_id": workspace_id, "restored": restored}
        try:
            _remove(retired)
        except OSError:
            result["cleanup_pending"] = str(retired)
        return result


def _workspace_store_lock(workspace_id: str, *, exclusive: bool = True):
    from mcp_lab.beads import _workspace_store_lock as beads_lock

    return beads_lock(workspace_id, exclusive=exclusive)
