"""Runtime helpers shared by the provider adapters.

Provider adapters run named, fixed-argv observations and changes through the
shared bounded process runner. These helpers keep their output cleaning and
execution environment consistent without each adapter redefining them.
"""
from __future__ import annotations

from pathlib import Path


def bounded_field(value: str, limit: int) -> str:
    """Trim one provider field to its bound and strip control characters."""
    cleaned = value.strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit]
    if any(ord(char) < 32 for char in cleaned):
        cleaned = "".join(char for char in cleaned if ord(char) >= 32)
    return cleaned


def host_environment() -> dict[str, str]:
    """Return the minimal isolated environment for host fixed-argv execution."""
    return {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/sbin:/usr/sbin",
        "HOME": str(Path.home()),
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
    }