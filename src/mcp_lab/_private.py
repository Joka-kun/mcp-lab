"""Shared private-state helpers reused by backup and store migration."""
from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path


def utc_stamp() -> str:
    """Sortable UTC timestamp used by backup IDs and migration receipts."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def remove_path(path: Path) -> None:
    """Remove a file or symlink, or a directory tree, without raising on absence."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)