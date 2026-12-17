"""Shared test helpers for MCP Lab's unittest suite."""
from __future__ import annotations

import subprocess


def git(cwd, *args: str, timeout: int = 15, env: dict[str, str] | None = None) -> str:
    """Run git in ``cwd`` and return trimmed stdout; mirrors the per-test git() helpers."""
    return subprocess.check_output(
        ["git", *args], cwd=cwd, timeout=timeout, text=True, env=env,
    ).strip()