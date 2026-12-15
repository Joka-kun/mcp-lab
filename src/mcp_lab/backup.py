"""Private, verified snapshots of MCP Lab state.

Backups live under the state root's ``backups`` directory by default and are
addressed by a stable sortable ID. State operations run as the owner of the
state root: the host CLI delegates to the Core container when the state root is
container-owned (see ``mcp_lab.deploy``), so no manual chown/chmod is needed.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import uuid
from collections.abc import Callable
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from pathlib import Path

from mcp_lab import run_store
from mcp_lab._process import run_bounded_process
from mcp_lab.state import (
    WORKFLOW_SCRATCH, _SCHEMA_VERSION, _assert_owned_private, default_state_dir,
    maintenance_lock, private_state_dir, remove_workflow_scratch, resolve_workspace,
)

BACKUP_DIRNAME = "backups"
BACKUP_ID_PREFIX = "backup-"
_LOCK_TIMEOUT_SECONDS = 30.0
_DISK_HEADROOM_BYTES = 64 << 20


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def default_backup_dir() -> Path:
    """The state root's backups directory; created on demand by the commands."""
    return private_state_dir().parent / BACKUP_DIRNAME


def new_backup_id() -> str:
    return f"{BACKUP_ID_PREFIX}{_utc_stamp()}-{uuid.uuid4().hex[:4]}"


def _directory_size(root: Path, *, skip: str | None = None) -> int:
    total = 0
    for parent, directories, files in root.walk():
        if skip in directories and parent == root:
            directories.remove(skip)
        for name in files:
            info = (parent / name).lstat()
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _inventory(root: Path, *, hash_files: bool = True, owner_only: bool = True) -> dict[str, str]:
    def check(path: Path) -> None:
        if owner_only:
            _assert_owned_private(path, directory=path.is_dir())
            return
        # Derived component state (Codebase Memory, Beads) keeps its own
        # permissive modes; only the type and owner invariants are enforced.
        info = path.lstat()
        if path.is_dir() != stat.S_ISDIR(info.st_mode) or (
            not path.is_dir() and not stat.S_ISREG(info.st_mode)
        ):
            raise PermissionError(f"MCP Lab backup path has an unsafe file type: {path.name}")
        if info.st_uid != os.getuid():
            raise PermissionError(f"MCP Lab backup path is not owned by the current user: {path.name}")

    check(root)
    records = {}
    for path in sorted(root.rglob("*")):
        check(path)
        if hash_files and path.is_file():
            with path.open("rb") as stream:
                records[path.relative_to(root).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    return records


def _check_spec_bindings(registry: Path) -> None:
    with closing(sqlite3.connect((registry / "state.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] < 9:
            return
        for (workspace_id,) in db.execute("SELECT workspace_id FROM workspace_bindings WHERE private_specs=1"):
            if str(uuid.UUID(workspace_id)) != workspace_id:
                raise ValueError("invalid private OpenSpec binding")
            store = registry / "specs" / workspace_id
            for path in (store / ".git" / "HEAD", store / "openspec" / "changes", store / "openspec" / "specs"):
                if not (path.is_file() if path.name == "HEAD" else path.is_dir()):
                    raise ValueError("incomplete private OpenSpec backup")
            from mcp_lab.git import run_git
            try:
                run_git(store, registry, "rev-parse", "--verify", "HEAD^{commit}")
                run_git(store, registry, "fsck", "--full", "--no-dangling")
            except (OSError, RuntimeError) as exc:
                raise ValueError("private OpenSpec Git history failed verification") from exc


def _check_database(path: Path) -> None:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("backup SQLite integrity check failed")


def _clean_uncommitted_runs(runs: Path, snapshot: Path) -> None:
    """Drop submission markers and run directories the registry never committed."""
    pending = tuple(runs.glob(run_store.SUBMISSION_PREFIX + "*"))
    if not pending:
        return
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as db:
        for marker in pending:
            run_id = marker.name.removeprefix(run_store.SUBMISSION_PREFIX)
            if not run_store.RUN_ID.fullmatch(run_id) or not marker.is_file():
                continue
            directory = runs / run_id
            legacy = directory / "run.json"
            if directory.is_dir() and not legacy.exists():
                row = db.execute("SELECT 1 FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
                if row is None:
                    shutil.rmtree(directory)
            marker.unlink()


def _copy_runs(source: Path, destination: Path, snapshot: Path) -> None:
    _inventory(source, hash_files=False)
    # Copy first and clean the copy: mutating the live runs directory before
    # the bundle is finalized would leave the state changed with no backup if
    # a later create_backup step fails. The live directory is cleaned only
    # after the bundle rename succeeds (see create_backup).
    shutil.copytree(source, destination)
    _clean_uncommitted_runs(destination, snapshot)


def _copy_private_tree(source: Path, destination: Path, label: str = "Beads") -> None:
    _assert_owned_private(source, directory=True)
    for path in source.rglob("*"):
        info = path.lstat()
        if info.st_uid != os.getuid() or not (
            stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        ):
            raise ValueError(f"{label} backup must contain only owned regular files and directories")
    shutil.copytree(source, destination)
    for path in destination.rglob("*"):
        path.chmod(0o700 if path.is_dir() else 0o600)


def _beads_runner(
    project_root: Path, workspace_id: str, workspace: Path, temporary: str, *,
    initialize: bool = False,
) -> Callable[..., dict]:
    from mcp_lab.artifacts import component_install_status
    from mcp_lab.beads import ensure_workspace_store, workspace_store_path

    store = (
        ensure_workspace_store(project_root, workspace_id)
        if initialize else workspace_store_path(workspace_id, workspace)
    )
    if (
        store.is_symlink()
        or not (store / "embeddeddolt").is_dir()
        or not (store / "config.yaml").is_file()
    ):
        raise ValueError("the workspace needs an initialized embedded Beads store")
    for path in store.rglob("*"):
        info = path.lstat()
        if info.st_uid != os.getuid() or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValueError("Beads store must contain only owned regular files and directories")
    manifest = project_root / "versions" / "components.lock.json"
    executable = component_install_status(
        project_root, "beads", manifest_path=manifest if manifest.is_file() else None,
    )
    if executable is None:
        raise ValueError("pinned Beads is not installed")

    def command(*arguments: str) -> dict:
        result = run_bounded_process(
            [str(executable), "--sandbox", "backup", *arguments],
            cwd=workspace,
            environment={
                "PATH": os.defpath, "HOME": temporary, "TMPDIR": temporary,
                "BEADS_DIR": str(store), "BD_DISABLE_METRICS": "1", "CI": "true",
                "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            },
            timeout_seconds=120,
            max_total_output_bytes=1024 * 1024,
        )
        if result.returncode:
            raise ValueError(f"Beads backup {arguments[0]} failed (exit {result.returncode})")
        if "--json" in arguments:
            response = json.loads(result.stdout)
            if not isinstance(response, dict):
                raise ValueError("invalid Beads backup response")
            return response
        return {}

    return command


def create_backup(
    destination: Path | None = None, *, beads_backup: Path | None = None,
    managed_beads: tuple[Path, str, Path] | None = None,
) -> Path:
    source = private_state_dir()
    if destination is None:
        directory = default_backup_dir()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination = directory / new_backup_id()
    else:
        destination = destination.parent.resolve(strict=True) / destination.name
    if destination.is_relative_to(source) or destination.exists() or destination.is_symlink():
        raise ValueError("choose a new backup destination outside the active state directory")
    if managed_beads is not None:
        if beads_backup is not None:
            raise ValueError("choose either managed Beads capture or an existing Beads backup")
        project_root, workspace_id, backup_dir = managed_beads
        _, workspace = resolve_workspace(workspace_id)
        _assert_owned_private(backup_dir, directory=True)
        beads_backup = backup_dir.resolve(strict=True)
        if any(
            destination.is_relative_to(root)
            or beads_backup.is_relative_to(root)
            or root.is_relative_to(beads_backup)
            for root in (source, workspace)
        ):
            raise ValueError("keep the native backup and bundle outside the workspace and active state")
    if beads_backup is not None and destination.is_relative_to(beads_backup.resolve(strict=True)):
        raise ValueError("choose a destination outside the Beads backup directory")

    cbm_source = source.parent / "codebase-memory"

    with maintenance_lock(exclusive=True, timeout=_LOCK_TIMEOUT_SECONDS), tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        bundle = Path(temp) / "bundle"
        bundle.mkdir(mode=0o700)
        content = bundle / "state"
        content.mkdir(mode=0o700)
        if managed_beads is not None:
            command = _beads_runner(project_root, workspace_id, workspace, temp)
            status = command("status", "--json")
            dolt = status.get("dolt")
            if not isinstance(dolt, dict) or dolt.get("backup_url") != beads_backup.as_uri():
                raise ValueError("Beads backup configuration must match the selected private local directory")
            synced = command("sync", "--json")
            if synced.get("synced") is not True:
                raise ValueError("Beads did not confirm backup sync")
        # Only the optional native export goes into a bundle. Never walk live
        # Dolt databases to size a registry snapshot. Sync may grow the export.
        needed = _directory_size(source, skip="beads") + _DISK_HEADROOM_BYTES
        if cbm_source.is_dir():
            needed += _directory_size(cbm_source)
        if beads_backup is not None:
            _assert_owned_private(beads_backup, directory=True)
            needed += _directory_size(beads_backup)
        free = shutil.disk_usage(destination.parent).free
        if free < needed:
            raise ValueError(
                f"not enough disk space for the backup: need about {needed} bytes, have {free}"
            )
        source_db = source / "state.sqlite3"
        _assert_owned_private(source_db, directory=False)
        target_db = content / source_db.name
        target_db.touch(mode=0o600)
        with (
            closing(sqlite3.connect(source_db.as_uri() + "?mode=ro", uri=True)) as original,
            closing(sqlite3.connect(target_db)) as snapshot,
        ):
            original.backup(snapshot)
        _check_database(target_db)
        remove_workflow_scratch(source / WORKFLOW_SCRATCH)
        runs = source / "runs"
        if runs.exists() or runs.is_symlink():
            _copy_runs(runs, content / "runs", target_db)
        specs = source / "specs"
        if os.path.lexists(specs):
            _copy_private_tree(specs, content / "specs", "OpenSpec")
        _check_spec_bindings(content)
        # Codebase Memory receipts and state live beside the registry under the
        # shared .state root; capture them (minus the transient runtime locks)
        # so a restore rebuilds the freshness evidence, not just the registry.
        cbm_destination = bundle / "codebase-memory"
        if cbm_source.is_dir():
            shutil.copytree(cbm_source, cbm_destination, ignore=shutil.ignore_patterns("runtime"))
        manifest = {
            "schema": 1,
            "state_dir": str(source),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "files": _inventory(content),
        }
        if cbm_destination.is_dir():
            manifest["codebase_memory_files"] = _inventory(cbm_destination, owner_only=False)
        if managed_beads is not None:
            manifest["beads_workspace"] = {"id": workspace_id, "path": str(workspace)}
        if beads_backup is not None:
            _copy_private_tree(beads_backup, bundle / "beads")
            manifest["beads_files"] = _inventory(bundle / "beads", owner_only=False)
            if not manifest["beads_files"]:
                raise ValueError("the Beads backup directory is empty")
        receipt = bundle / "manifest.json"
        receipt.touch(mode=0o600)
        receipt.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        bundle.rename(destination)
        # The bundle is durable: now clean the live runs directory. The
        # snapshot database lives inside the published bundle.
        _clean_uncommitted_runs(runs, destination / "state" / source_db.name)
    return destination


def _read_manifest(bundle: Path) -> dict:
    bundle = bundle.absolute()
    _assert_owned_private(bundle, directory=True)
    receipt = bundle / "manifest.json"
    _assert_owned_private(receipt, directory=False)
    manifest = json.loads(receipt.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema") != 1:
        raise ValueError("unsupported backup manifest schema version")
    if (
        not isinstance(manifest, dict)
        or not isinstance(manifest.get("state_dir"), str)
        or not isinstance(manifest.get("files"), dict)
        or "state.sqlite3" not in manifest["files"]
    ):
        raise ValueError("backup manifest or file checksums do not match")
    if os.path.lexists(bundle / "state" / "beads"):
        raise ValueError("Beads data must be a separate native backup outside the registry")
    beads = bundle / "beads"
    if "beads_files" in manifest or beads.exists() or beads.is_symlink():
        if not isinstance(manifest.get("beads_files"), dict) or _inventory(beads, owner_only=False) != manifest["beads_files"]:
            raise ValueError("Beads backup file checksums do not match")
    return manifest


def resolve_backup(reference: Path | str) -> Path:
    """Resolve a backup ID or path to an absolute bundle directory."""
    path = Path(reference)
    if path.exists() or path.is_symlink():
        return path
    candidate = default_backup_dir() / str(reference)
    if candidate.is_dir():
        return candidate
    raise ValueError(f"backup not found: {reference}")


def list_backups() -> list[dict]:
    """List valid backup bundles in the default directory, newest first."""
    directory = default_backup_dir()
    if not directory.is_dir():
        return []
    items = []
    for child in sorted(directory.iterdir()):
        receipt = child / "manifest.json"
        if not child.is_dir() or not receipt.is_file():
            continue
        try:
            manifest = json.loads(receipt.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(manifest, dict) or manifest.get("schema") != 1:
            continue
        items.append({
            "id": child.name,
            "path": str(child),
            "created_at": manifest.get("created_at"),
            "state_dir": manifest.get("state_dir"),
            "file_count": len(manifest.get("files") or {}),
        })
    items.sort(key=lambda item: str(item["id"]), reverse=True)
    return items


def verify_backup(reference: Path | str) -> dict:
    bundle = resolve_backup(reference)
    manifest = _read_manifest(bundle)
    content = (bundle / "state").absolute()
    if _inventory(content) != manifest["files"]:
        raise ValueError("backup manifest or file checksums do not match")
    _check_database(content / "state.sqlite3")
    _check_spec_bindings(content)
    if "codebase_memory_files" in manifest:
        cbm = (bundle / "codebase-memory").absolute()
        if _inventory(cbm, owner_only=False) != manifest["codebase_memory_files"]:
            raise ValueError("Codebase Memory backup checksums do not match")
    return manifest


def verify_latest_backup() -> dict:
    items = list_backups()
    if not items:
        raise ValueError("no backups found to verify")
    return verify_backup(items[0]["path"])


def _check_restore_compatibility(manifest: dict, bundle: Path) -> None:
    if manifest.get("schema") != 1:
        raise ValueError("unsupported backup schema version")
    database = bundle / "state" / "state.sqlite3"
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            version = int(db.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.Error as exc:
        raise ValueError("backup database is not readable") from exc
    if version > _SCHEMA_VERSION:
        raise ValueError(
            f"backup schema version {version} is newer than the supported {_SCHEMA_VERSION}"
        )


def restore_backup(reference: Path | str, *, lock_timeout: float = _LOCK_TIMEOUT_SECONDS) -> Path:
    bundle = resolve_backup(reference)
    manifest = _read_manifest(bundle)
    _check_restore_compatibility(manifest, bundle)
    configured = default_state_dir()
    destination = configured.parent.resolve(strict=True) / configured.name
    if str(destination) != manifest["state_dir"]:
        raise ValueError("restore requires the original absolute MCP Lab state path")
    has_cbm = "codebase_memory_files" in manifest
    cbm_destination = destination.parent / "codebase-memory"
    stamp = _utc_stamp()
    with maintenance_lock(exclusive=True, timeout=lock_timeout), tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        staged = Path(temp) / "state"
        _inventory(bundle / "state", hash_files=False)
        shutil.copytree(bundle / "state", staged)
        if _inventory(staged) != manifest["files"]:
            raise ValueError("backup manifest or file checksums do not match")
        _check_database(staged / "state.sqlite3")
        _check_spec_bindings(staged)
        live_specs = destination / "specs"
        if os.path.lexists(live_specs):
            _assert_owned_private(live_specs, directory=True)
            if any(not (staged / "specs" / child.name).is_dir() for child in live_specs.iterdir()):
                raise ValueError("backup omits live OpenSpec stores; preserve them before restoring")
        # Validate all captured data before moving any live directory.
        staged_cbm = None
        if has_cbm:
            staged_cbm = Path(temp) / "codebase-memory"
            shutil.copytree(bundle / "codebase-memory", staged_cbm)
            if _inventory(staged_cbm, owner_only=False) != manifest["codebase_memory_files"]:
                raise ValueError("Codebase Memory backup checksums do not match")

        # Registry restore must keep live external stores, even if an optional
        # native export is present. Only restore_beads may roll back tasks.
        stores = destination / "beads"
        try:
            _assert_owned_private(stores, directory=True)
        except FileNotFoundError:
            has_stores = False
        else:
            has_stores = True
        saved_state = destination.parent / f"pre-restore-{stamp}"
        # Register compensation only after each successful rename. ExitStack
        # unwinds in reverse order, even when one compensation itself fails.
        with ExitStack() as rollback:
            for incoming, active, saved in (
                (staged, destination, saved_state),
                (staged_cbm, cbm_destination, cbm_destination.parent / f"pre-restore-cbm-{stamp}"),
            ):
                if incoming is None:
                    continue
                if active.exists() or active.is_symlink():
                    active.rename(saved)
                    rollback.callback(saved.rename, active)
                incoming.rename(active)
                rollback.callback(_remove, active)
            # Last operation under the exclusive barrier. On rename failure
            # the stores are still inside saved_state and roll back with it.
            if has_stores:
                (saved_state / "beads").rename(stores)
            rollback.pop_all()
    return destination


def restore_beads(bundle: Path, *, project_root: Path, workspace_id: str) -> None:
    _, workspace = resolve_workspace(workspace_id)
    bundle = bundle.absolute()
    with maintenance_lock(exclusive=True, timeout=_LOCK_TIMEOUT_SECONDS), tempfile.TemporaryDirectory(dir=private_state_dir()) as temp:
        manifest = verify_backup(bundle)
        if manifest.get("beads_workspace") != {"id": workspace_id, "path": str(workspace)}:
            raise ValueError("Beads restore requires a managed backup for the original registered workspace")
        if not manifest.get("beads_files"):
            raise ValueError("the bundle does not contain a Beads backup")
        staged = Path(temp) / "beads"
        _copy_private_tree(bundle / "beads", staged)
        if _inventory(staged, owner_only=False) != manifest["beads_files"]:
            raise ValueError("Beads backup file checksums do not match")
        command = _beads_runner(project_root, workspace_id, workspace, temp, initialize=True)
        command("restore", str(staged), "--force")
