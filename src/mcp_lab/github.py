"""Bounded authenticated GitHub transport shared by project reads and delivery."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from mcp_lab._process import run_bounded_process
from mcp_lab.orchestrator import _environment

_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}")


def _github(gh: str, home: Path, environment: dict[str, str], *args: str) -> Any:
    result = run_bounded_process(
        [gh, "api", "--hostname", "github.com", *args],
        cwd=home, environment=_environment(home) | environment,
        timeout_seconds=90, max_total_output_bytes=1024 * 1024,
    )
    if result.returncode:
        raise RuntimeError(f"GitHub API request failed (exit {result.returncode}); check authentication and repository access")
    return json.loads(result.stdout)


def _github_environment(gh: str) -> dict[str, str]:
    config = os.environ.get("GH_CONFIG_DIR") or str(
        Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "gh"
    )
    return {
        "PATH": os.pathsep.join((str(Path(gh).parent), os.defpath)),
        "GH_CONFIG_DIR": config,
        "GH_PROMPT_DISABLED": "1",
        "GH_HOST": "github.com",
        **{key: os.environ[key] for key in ("GH_TOKEN", "GITHUB_TOKEN") if os.environ.get(key)},
    }


def repository_name(value: str) -> str:
    if not _REPOSITORY.fullmatch(value) or value.split("/")[1] in {".", ".."}:
        raise ValueError("specify the GitHub repository as owner/name")
    return value.lower()
