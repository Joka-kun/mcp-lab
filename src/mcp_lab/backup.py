"""Private, verified snapshots of MCP Lab state."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path

from mcp_lab.state import _assert_owned_private, default_state_dir, maintenance_lock, private_state_dir


def _inventory(root: Path, *, hash_files: bool = True) -> dict[str, str]:
    _assert_owned_private(root, directory=True)
    records = {}
    for path in sorted(root.rglob("*")):
        _assert_owned_private(path, directory=path.is_dir())
        if hash_files and path.is_file():
            with path.open("rb") as stream:
                records[path.relative_to(root).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    return records


def _check_database(path: Path) -> None:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("backup SQLite integrity check failed")


def _copy_beads_backup(source: Path, destination: Path) -> None:
    _assert_owned_private(source, directory=True)
    for path in source.rglob("*"):
        info = path.lstat()
        if info.st_uid != os.getuid() or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValueError("Beads backup must contain only owned regular files and directories")
    shutil.copytree(source, destination)
    for path in destination.rglob("*"):
        path.chmod(0o700 if path.is_dir() else 0o600)


def create_backup(destination: Path, *, beads_backup: Path | None = None) -> Path:
    source = private_state_dir()
    destination = destination.parent.resolve(strict=True) / destination.name
    if destination.is_relative_to(source) or destination.exists() or destination.is_symlink():
        raise ValueError("choose a new backup destination outside the active state directory")
    with maintenance_lock(exclusive=True), tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        bundle = Path(temp) / "bundle"
        bundle.mkdir(mode=0o700)
        content = bundle / "state"
        content.mkdir(mode=0o700)
        source_db = source / "state.sqlite3"
        _assert_owned_private(source_db, directory=False)
        if (source / "runs").exists() or (source / "runs").is_symlink():
            _inventory(source / "runs", hash_files=False)
            shutil.copytree(source / "runs", content / "runs")
        target_db = content / source_db.name
        target_db.touch(mode=0o600)
        with (
            closing(sqlite3.connect(source_db.as_uri() + "?mode=ro", uri=True)) as original,
            closing(sqlite3.connect(target_db)) as snapshot,
        ):
            original.backup(snapshot)
        _check_database(target_db)
        manifest = {"schema": 1, "state_dir": str(source), "files": _inventory(content)}
        if beads_backup is not None:
            if destination.is_relative_to(beads_backup.resolve(strict=True)):
                raise ValueError("choose a destination outside the Beads backup directory")
            _copy_beads_backup(beads_backup, bundle / "beads")
            manifest["beads_files"] = _inventory(bundle / "beads")
            if not manifest["beads_files"]:
                raise ValueError("the Beads backup directory is empty")
        receipt = bundle / "manifest.json"
        receipt.touch(mode=0o600)
        receipt.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        bundle.rename(destination)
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
        if not isinstance(manifest.get("beads_files"), dict) or _inventory(beads) != manifest["beads_files"]:
            raise ValueError("Beads backup file checksums do not match")
    return manifest


def verify_backup(bundle: Path) -> dict:
    manifest = _read_manifest(bundle)
    content = (bundle / "state").absolute()
    if _inventory(content) != manifest["files"]:
        raise ValueError("backup manifest or file checksums do not match")
    _check_database(content / "state.sqlite3")
    return manifest


def restore_backup(bundle: Path) -> Path:
    manifest = _read_manifest(bundle)
    configured = default_state_dir()
    destination = configured.parent.resolve(strict=True) / configured.name
    if str(destination) != manifest["state_dir"]:
        raise ValueError("restore requires the original absolute MCP Lab state path")
    if destination.exists() or destination.is_symlink():
        raise ValueError("stop MCP Lab and move the current state aside before restoring")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        staged = Path(temp) / "state"
        _inventory(bundle / "state", hash_files=False)
        shutil.copytree(bundle / "state", staged)
        if _inventory(staged) != manifest["files"]:
            raise ValueError("backup manifest or file checksums do not match")
        _check_database(staged / "state.sqlite3")
        staged.rename(destination)
    return destination
