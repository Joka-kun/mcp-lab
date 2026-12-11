"""Shared Docker availability probe for integration tests.

The worker image bundles the Docker CLI client, but the isolated worker has
no Docker daemon socket of its own. Integration tests must therefore skip
when the daemon is unreachable, not merely when the CLI binary is absent.
"""
from __future__ import annotations

import shutil
import subprocess


def docker_daemon_available() -> bool:
    """True when the docker CLI exists and can reach a live daemon."""
    if shutil.which("docker") is None:
        return False
    try:
        completed = subprocess.run(
            ["docker", "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0