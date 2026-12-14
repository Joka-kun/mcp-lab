"""Immutable build identity stamped into the distribution.

The image build writes a small JSON stamp (``/opt/mcp-lab/build.json`` by
default) carrying the Git SHA it was built from; the operator can point
``MCP_LAB_BUILD_STAMP`` at any stamp file. Product, MCP contract and schema
versions are in-source constants and are always reported. A checkout or
development install without a stamp reports an unknown build SHA — never an
inferred one.
"""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any

STAMP_ENVIRONMENT = "MCP_LAB_BUILD_STAMP"
IMAGE_STAMP = Path("/opt/mcp-lab/build.json")
_MAX_STAMP_BYTES = 4096
_GIT_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")


def stamp_path() -> Path | None:
    """The configured stamp file, or the image stamp when it exists."""
    configured = os.environ.get(STAMP_ENVIRONMENT)
    if configured:
        return Path(configured)
    return IMAGE_STAMP if IMAGE_STAMP.is_file() else None


def stamp() -> dict[str, Any]:
    """Build identity without a Git subprocess: contract constants plus stamps."""
    from mcp_lab import __version__
    from mcp_lab.state import _SCHEMA_VERSION
    from mcp_lab.status import MCP_INTERFACE_VERSION

    identity: dict[str, Any] = {
        "product_version": __version__,
        "mcp_interface_version": MCP_INTERFACE_VERSION,
        "schema_version": _SCHEMA_VERSION,
        "git_sha": "unknown",
        "image_id": None,
    }
    try:
        path = stamp_path()
        if path is None:
            return identity
        # The operator-configured path can refer to a FIFO or a large file.
        # Inspect the opened descriptor and never perform an unbounded read.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_STAMP_BYTES:
                return identity
            raw = stream.read(_MAX_STAMP_BYTES + 1)
        if len(raw) > _MAX_STAMP_BYTES:
            return identity
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return identity
    if not isinstance(data, dict):
        return identity
    git_sha = data.get("git_sha")
    if isinstance(git_sha, str) and _GIT_SHA.fullmatch(git_sha):
        identity["git_sha"] = git_sha
    image_id = data.get("image_id")
    if isinstance(image_id, str) and _IMAGE_ID.fullmatch(image_id):
        identity["image_id"] = image_id
    return identity