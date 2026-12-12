"""Private, verified snapshots of MCP Lab state."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from mcp_lab import run_store
from mcp_lab._process import run_bounded_process
from mcp_lab.state import (
    WORKFLOW_SCRATCH, _assert_owned_private, default_state_dir, maintenance_lock,
    private_state_dir, remove_workflow_scratch, resolve_workspace,
)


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


def _copy_beads_backup(source: Path, destination: Path) -> None:
    _assert_owned_private(source, directory=True)
    for path in source.rglob("*"):
        info = path.lstat()
        if info.st_uid != os.getuid() or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValueError("Beads backup must contain only owned regular files and directories")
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
    destination: Path, *, beads_backup: Path | None = None,
    managed_beads: tuple[Path, str, Path] | None = None,
) -> Path:
    source = private_state_dir()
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
    with maintenance_lock(exclusive=True), tempfile.TemporaryDirectory(dir=destination.parent) as temp:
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
        # Codebase Memory receipts and state live beside the registry under the
        # shared .state root; capture them (minus the transient runtime locks)
        # so a restore rebuilds the freshness evidence, not just the registry.
        cbm_source = source.parent / "codebase-memory"
        cbm_destination = bundle / "codebase-memory"
        if cbm_source.is_dir():
            shutil.copytree(cbm_source, cbm_destination, ignore=shutil.ignore_patterns("runtime"))
        manifest = {"schema": 1, "state_dir": str(source), "files": _inventory(content)}
        if cbm_destination.is_dir():
            manifest["codebase_memory_files"] = _inventory(cbm_destination, owner_only=False)
        if managed_beads is not None:
            manifest["beads_workspace"] = {"id": workspace_id, "path": str(workspace)}
        if beads_backup is not None:
            _copy_beads_backup(beads_backup, bundle / "beads")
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
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema") != 1
        or not isinstance(manifest.get("state_dir"), str)
        or not isinstance(manifest.get("files"), dict)
        or "state.sqlite3" not in manifest["files"]
    ):
        raise ValueError("backup manifest or file checksums do not match")
    beads = bundle / "beads"
    if "beads_files" in manifest or beads.exists() or beads.is_symlink():
        if not isinstance(manifest.get("beads_files"), dict) or _inventory(beads, owner_only=False) != manifest["beads_files"]:
            raise ValueError("Beads backup file checksums do not match")
    return manifest


def verify_backup(bundle: Path) -> dict:
    manifest = _read_manifest(bundle)
    content = (bundle / "state").absolute()
    if _inventory(content) != manifest["files"]:
        raise ValueError("backup manifest or file checksums do not match")
    _check_database(content / "state.sqlite3")
    if "codebase_memory_files" in manifest:
        cbm = (bundle / "codebase-memory").absolute()
        if _inventory(cbm, owner_only=False) != manifest["codebase_memory_files"]:
            raise ValueError("Codebase Memory backup checksums do not match")
    return manifest


def restore_backup(bundle: Path) -> Path:
    manifest = _read_manifest(bundle)
    configured = default_state_dir()
    destination = configured.parent.resolve(strict=True) / configured.name
    if str(destination) != manifest["state_dir"]:
        raise ValueError("restore requires the original absolute MCP Lab state path")
    if destination.exists() or destination.is_symlink():
        raise ValueError("stop MCP Lab and move the current state aside before restoring")
    has_cbm = "codebase_memory_files" in manifest
    cbm_source = bundle / "codebase-memory"
    cbm_destination = destination.parent / "codebase-memory"
    if has_cbm and (cbm_destination.exists() or cbm_destination.is_symlink()):
        raise ValueError("move the current Codebase Memory state aside before restoring")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        staged = Path(temp) / "state"
        _inventory(bundle / "state", hash_files=False)
        shutil.copytree(bundle / "state", staged)
        if _inventory(staged) != manifest["files"]:
            raise ValueError("backup manifest or file checksums do not match")
        _check_database(staged / "state.sqlite3")
        # Stage and verify Codebase Memory before publishing the state so a
        # checksum mismatch cannot leave the state published without its cbm.
        staged_cbm = None
        if has_cbm:
            staged_cbm = Path(temp) / "codebase-memory"
            shutil.copytree(cbm_source, staged_cbm)
            if _inventory(staged_cbm, owner_only=False) != manifest["codebase_memory_files"]:
                raise ValueError("Codebase Memory backup checksums do not match")
        staged.rename(destination)
        if staged_cbm is not None:
            staged_cbm.rename(cbm_destination)
    return destination


def restore_beads(bundle: Path, *, project_root: Path, workspace_id: str) -> None:
    _, workspace = resolve_workspace(workspace_id)
    bundle = bundle.absolute()
    with maintenance_lock(exclusive=True), tempfile.TemporaryDirectory(dir=private_state_dir()) as temp:
        manifest = verify_backup(bundle)
        if manifest.get("beads_workspace") != {"id": workspace_id, "path": str(workspace)}:
            raise ValueError("Beads restore requires a managed backup for the original registered workspace")
        if not manifest.get("beads_files"):
            raise ValueError("the bundle does not contain a Beads backup")
        staged = Path(temp) / "beads"
        _copy_beads_backup(bundle / "beads", staged)
        if _inventory(staged, owner_only=False) != manifest["beads_files"]:
            raise ValueError("Beads backup file checksums do not match")
        command = _beads_runner(project_root, workspace_id, workspace, temp, initialize=True)
        command("restore", str(staged), "--force")
