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
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from mcp_lab import run_store
from mcp_lab._process import run_bounded_process
from mcp_lab.state import (
    WORKFLOW_SCRATCH, _SCHEMA_VERSION, _assert_owned_private, _restore_intent_path, default_state_dir,
    list_workspaces, maintenance_lock, private_state_dir, remove_workflow_scratch,
    resolve_workspace,
)
from mcp_lab.store_migration import RECEIPT_DIRNAME, receipt as migration_receipt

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
            from mcp_lab.spec_storage import verify_history
            verify_history(store, registry)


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

def _beads_store_targets() -> tuple[list[tuple[str, Path, Path]], list[dict[str, str]]]:
    """Registered workspaces with an initialized Beads store, plus those without one.

    Resolution goes through the registered workspace ID, so a workspace with
    competing local and external stores fails closed here instead of exporting
    from whichever store happened to resolve first.
    """
    from mcp_lab.beads import _external_store_is_valid, workspace_store_path

    ready: list[tuple[str, Path, Path]] = []
    skipped: list[dict[str, str]] = []
    for workspace in list_workspaces():
        _, root = resolve_workspace(workspace.id)
        store = workspace_store_path(workspace.id, root)
        if _external_store_is_valid(store):
            ready.append((workspace.id, root, store))
        else:
            skipped.append({"id": workspace.id, "name": workspace.name, "store": str(store)})
    return ready, skipped


def _sync_beads_export(
    project_root: Path, export_root: Path, temporary: str,
) -> tuple[dict[str, dict[str, str]], list[dict[str, str]]]:
    """Sync every registered workspace's native Beads backup into ``export_root``.

    A store must already point at its own private export subdirectory. MCP Lab
    never rewrites a live store's backup remote, so an unconfigured store fails
    closed with the exact remote the operator needs to set.

    Runs outside the exclusive maintenance barrier: it reads each workspace's own
    Beads store and the private export root, never the registry.
    """
    targets, skipped = _beads_store_targets()
    if not targets:
        raise ValueError("no registered workspace has an initialized Beads store to export")
    synced: dict[str, dict[str, str]] = {}
    for workspace_id, workspace, _store in targets:
        destination = export_root / workspace_id
        if destination.exists() or destination.is_symlink():
            _assert_owned_private(destination, directory=True)
        else:
            destination.mkdir(mode=0o700)
        command = _beads_runner(project_root, workspace_id, workspace, temporary)
        backup_uri = destination.as_uri()
        dolt = command("status", "--json").get("dolt")
        if not isinstance(dolt, dict) or dolt.get("backup_url") != backup_uri:
            raise ValueError(
                f"Beads backup for workspace {workspace_id} must point at {backup_uri}; "
                "set that store's native backup remote before exporting"
            )
        if command("sync", "--json").get("synced") is not True:
            raise ValueError(f"Beads did not confirm backup sync for workspace {workspace_id}")
        synced[workspace_id] = {
            "id": workspace_id, "path": str(workspace), "backup_uri": backup_uri,
        }
    return synced, skipped


def create_backup(
    destination: Path | None = None, *, beads_backup: Path | None = None,
    managed_beads: tuple[Path, str, Path] | None = None,
    beads_export: tuple[Path, Path] | None = None,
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
    if sum(item is not None for item in (beads_backup, managed_beads, beads_export)) > 1:
        raise ValueError(
            "choose one Beads source: an existing backup, one managed workspace, "
            "or a multi-workspace export"
        )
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

    export_project_root: Path | None = None
    export_root: Path | None = None
    export_synced: dict[str, dict[str, str]] = {}
    export_skipped: list[dict[str, str]] = []
    if beads_export is not None:
        export_project_root, requested_export = beads_export
        export_root = requested_export.parent.resolve(strict=True) / requested_export.name
        _assert_owned_private(export_root, directory=True)
        if export_root.is_relative_to(source) or source.is_relative_to(export_root):
            raise ValueError("keep the Beads export outside the active state directory")
        if destination.is_relative_to(export_root) or export_root.is_relative_to(destination):
            raise ValueError("keep the Beads export and the bundle in separate directories")
        for item in list_workspaces():
            workspace_root = Path(item.path)
            if export_root.is_relative_to(workspace_root) or workspace_root.is_relative_to(export_root):
                raise ValueError("keep the Beads export outside every registered workspace")
        # Native Beads sync talks to each workspace's store, not to the registry.
        # Run it before the exclusive maintenance barrier so a multi-workspace
        # export never leaves the Core worker and the MCP tools unable to read
        # state for the whole sync.
        with tempfile.TemporaryDirectory() as sync_home:
            export_synced, export_skipped = _sync_beads_export(export_project_root, export_root, sync_home)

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
        if export_root is not None:
            needed += _directory_size(export_root)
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
        if export_root is not None:
            bundled = bundle / "beads"
            bundled.mkdir(mode=0o700)
            for store_id in sorted(export_synced):
                _copy_private_tree(export_root / store_id, bundled / store_id)
            manifest["beads_stores"] = {key: export_synced[key] for key in sorted(export_synced)}
            manifest["beads_files"] = _inventory(bundled, owner_only=False)
            manifest["beads_export_skipped"] = export_skipped
            if not manifest["beads_files"]:
                raise ValueError("the Beads export contains no files")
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
    if os.path.lexists(bundle / "state" / RECEIPT_DIRNAME):
        raise ValueError("registry backup cannot replace live migration receipts")
    beads = bundle / "beads"
    stores = _manifest_beads_stores(manifest)
    if stores is not None:
        if not beads.is_dir() or beads.is_symlink():
            raise ValueError("the Beads export is missing from the bundle")
        layout = {child.name for child in beads.iterdir()}
        if layout != set(stores) or any(not child.is_dir() or child.is_symlink() for child in beads.iterdir()):
            raise ValueError("the Beads export does not match the recorded workspace stores")
    if "beads_files" in manifest or beads.exists() or beads.is_symlink():
        if not isinstance(manifest.get("beads_files"), dict) or _inventory(beads, owner_only=False) != manifest["beads_files"]:
            raise ValueError("Beads backup file checksums do not match")
    return manifest


def _manifest_beads_stores(manifest: dict) -> dict[str, dict[str, str]] | None:
    """Validate the multi-workspace export section, if the manifest carries one."""
    stores = manifest.get("beads_stores")
    if stores is None:
        return None
    from mcp_lab.beads import _WORKSPACE_ID

    if not isinstance(stores, dict) or not stores:
        raise ValueError("Beads export manifest must map every workspace ID to its store")
    for workspace_id, entry in stores.items():
        if (
            not _WORKSPACE_ID.fullmatch(workspace_id)
            or not isinstance(entry, dict)
            or set(entry) != {"id", "path", "backup_uri"}
            or entry["id"] != workspace_id
            or not isinstance(entry["path"], str)
            or not isinstance(entry["backup_uri"], str)
            or not entry["backup_uri"].startswith("file://")
        ):
            raise ValueError("Beads export manifest entry is invalid")
    return stores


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
            "beads_stores": len(manifest.get("beads_stores") or {}),
            "file_count": len(manifest.get("files") or {}),
            "beads_export_skipped": len(manifest.get("beads_export_skipped") or []),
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


def _check_live_migrations(directory: Path, staged: Path) -> None:
    """Keep live quarantines reachable by their registered workspace ID and path."""
    from mcp_lab.beads import _WORKSPACE_ID

    # A project move updates the registry, not the historical receipt. Read
    # the current mapping without initializing or upgrading a damaged registry.
    live = directory.parent / "state.sqlite3"
    try:
        _assert_owned_private(live, directory=False)
        with closing(sqlite3.connect(live.as_uri() + "?mode=ro", uri=True)) as db:
            registered = dict(db.execute("SELECT id, root_path FROM workspaces"))
    except (FileNotFoundError, sqlite3.Error):
        registered = None  # Disaster recovery: fall back to the recorded path.

    with closing(sqlite3.connect((staged / "state.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        for child in directory.iterdir():
            if not _WORKSPACE_ID.fullmatch(child.name):
                continue  # Inactive staging and cleanup directories.
            _assert_owned_private(child, directory=True)
            recorded = migration_receipt(child.name)
            if recorded is None:
                continue
            expected = registered.get(child.name) if registered is not None else recorded.get("path")
            row = db.execute("SELECT root_path FROM workspaces WHERE id=?", (child.name,)).fetchone()
            if recorded.get("workspace_id") != child.name or (expected is not None and row != (expected,)):
                raise ValueError("backup omits or relocates a workspace with a live migration receipt")


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _restore_entry_present(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _restore_rename(source: Path, target: Path) -> None:
    if _restore_entry_present(target):
        raise FileExistsError("a registry restore destination already exists")
    source.rename(target)
    _sync_directory(source.parent)
    if source.parent != target.parent:
        _sync_directory(target.parent)


def _apply_restore(destination: Path, bundle: Path, moves: list[tuple[Path, Path]]) -> None:
    """Commit a verified restore under the exclusive barrier, or leave it fenced."""
    intent = _restore_intent_path(destination)
    descriptor = os.open(intent, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump({
            "schema": 1,
            "registry": str(destination),
            "backup": str(bundle.absolute()),
            "renames": [[str(source), str(target)] for source, target in moves],
        }, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    _sync_directory(intent.parent)

    def finish() -> None:
        intent.unlink()
        _sync_directory(intent.parent)

    completed: list[tuple[Path, Path]] = []
    for source, target in moves:
        try:
            _restore_rename(source, target)
        except OSError:
            # A failed sync or ambiguous rename must retain the fence.
            if not _restore_entry_present(source) or _restore_entry_present(target):
                raise
            # Stop if compensation fails. Continuing could remove a directory
            # which still holds the only live copy of Beads or migration receipts.
            for old, new in reversed(completed):
                _restore_rename(new, old)
            finish()
            raise
        completed.append((source, target))
    finish()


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

        # Neither the workspace quarantines nor live Beads stores are rolled
        # back by a registry restore. Keep the corresponding receipts live too.
        keep = []
        for path in (destination / RECEIPT_DIRNAME, destination / "beads"):
            try:
                _assert_owned_private(path, directory=True)
            except FileNotFoundError:
                continue
            if path.name == RECEIPT_DIRNAME:
                _check_live_migrations(path, staged)
            keep.append(path)
        saved_state = destination.parent / f"pre-restore-{stamp}"
        moves = []
        for incoming, active, saved in (
            (staged, destination, saved_state),
            (staged_cbm, cbm_destination, cbm_destination.parent / f"pre-restore-cbm-{stamp}"),
        ):
            if incoming is None:
                continue
            if _restore_entry_present(active):
                moves.append((active, saved))
            moves.append((incoming, active))
        moves.extend((saved_state / path.name, path) for path in keep)
        _apply_restore(destination, bundle, moves)
    return destination


def restore_beads(bundle: Path, *, project_root: Path, workspace_id: str) -> None:
    """Restore one workspace's Beads store from a bundle.

    A bundle carries either a legacy managed single-workspace backup or a
    multi-workspace native export keyed by workspace UUID. Only the selected
    workspace's export is staged and restored; other stores in the bundle are
    restored by their own call.
    """
    _, workspace = resolve_workspace(workspace_id)
    bundle = bundle.absolute()
    with maintenance_lock(exclusive=True, timeout=_LOCK_TIMEOUT_SECONDS), tempfile.TemporaryDirectory(dir=private_state_dir()) as temp:
        manifest = verify_backup(bundle)
        stores = _manifest_beads_stores(manifest)
        if stores is not None:
            entry = stores.get(workspace_id)
            if entry is None or entry["path"] != str(workspace):
                raise ValueError(
                    "Beads restore requires an export captured for the original registered workspace"
                )
            prefix = f"{workspace_id}/"
            records = {
                key.removeprefix(prefix): value
                for key, value in (manifest.get("beads_files") or {}).items()
                if key.startswith(prefix)
            }
            if not records:
                raise ValueError("the bundle does not contain this workspace's Beads backup")
            source = bundle / "beads" / workspace_id
        else:
            if manifest.get("beads_workspace") != {"id": workspace_id, "path": str(workspace)}:
                raise ValueError("Beads restore requires a managed backup for the original registered workspace")
            if not manifest.get("beads_files"):
                raise ValueError("the bundle does not contain a Beads backup")
            records = manifest["beads_files"]
            source = bundle / "beads"
        staged = Path(temp) / "beads"
        _copy_private_tree(source, staged)
        if _inventory(staged, owner_only=False) != records:
            raise ValueError("Beads backup file checksums do not match")
        command = _beads_runner(project_root, workspace_id, workspace, temp, initialize=True)
        command("restore", str(staged), "--force")
