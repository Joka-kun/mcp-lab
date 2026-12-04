"""Read and validate the candidate upstream component manifest."""
from __future__ import annotations

import json
import os
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED_COMPONENTS = {"beads", "openspec", "codebase-memory", "superpowers"}
_REQUIRED_LINUX_ARCHES = {"linux/amd64", "linux/arm64"}


def default_manifest_path() -> Path:
    configured = os.environ.get("MCP_LAB_COMPONENTS_MANIFEST")
    if configured:
        return Path(configured).expanduser().resolve()
    root = Path(os.environ.get("MCP_LAB_ROOT", Path(__file__).resolve().parents[2])).expanduser()
    return root.resolve() / "versions" / "components.lock.json"


def load_manifest(path: Path | None = None) -> dict[str, Any]:
    """Load a manifest once per path and return a detached copy."""
    return deepcopy(_load_manifest(str((path or default_manifest_path()).resolve())))


@lru_cache(maxsize=4)
def _load_manifest(path: str) -> dict[str, Any]:
    manifest_path = Path(path)
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read component manifest: {manifest_path.name}") from exc
    validate_manifest(data)
    return data


def validate_manifest(data: Any) -> None:
    if (
        not isinstance(data, dict)
        or type(data.get("schema_version")) is not int
        or data["schema_version"] != 1
    ):
        raise ValueError("component manifest must be a schema_version 1 object")
    if data.get("product") != "MCP Lab":
        raise ValueError("component manifest product identity mismatch")

    components = data.get("components")
    if not isinstance(components, list):
        raise ValueError("components must be an array")
    by_id = {item.get("id"): item for item in components if isinstance(item, dict)}
    if set(by_id) != _REQUIRED_COMPONENTS or len(by_id) != len(components):
        raise ValueError("manifest must contain exactly the four mandatory Developer Ecosystem components")

    for component_id, component in by_id.items():
        if component.get("status") != "candidate":
            raise ValueError(f"{component_id}: unverified components must remain candidates")
        verification = component.get("verification")
        if not isinstance(verification, dict) or verification.get("status") not in {"pending", "partial"}:
            raise ValueError(f"{component_id}: qualification must remain pending or partial until native checks pass")
        required = verification.get("required")
        if not isinstance(required, list) or not required:
            raise ValueError(f"{component_id}: qualification must list remaining native checks")
        if verification["status"] == "partial":
            evidence = verification.get("evidence")
            if not isinstance(evidence, list) or not evidence or any(
                not isinstance(item, str) or not item.strip() for item in evidence
            ):
                raise ValueError(f"{component_id}: partial qualification requires concrete evidence")
        artifacts = component.get("artifacts")
        if component_id == "superpowers":
            if not isinstance(component.get("commit"), str) or not re.fullmatch(r"[0-9a-f]{40}", component["commit"]):
                raise ValueError("superpowers must pin an exact Git commit")
            continue
        if not isinstance(artifacts, dict) or set(artifacts) != _REQUIRED_LINUX_ARCHES:
            raise ValueError(f"{component_id}: both Linux architectures must be pinned")
        for architecture, artifact in artifacts.items():
            if not isinstance(artifact, dict):
                raise ValueError(f"{component_id}/{architecture}: artifact must be an object")
            if not isinstance(artifact.get("name"), str) or not artifact["name"]:
                raise ValueError(f"{component_id}/{architecture}: artifact name is required")
            if not isinstance(artifact.get("size_bytes"), int) or artifact["size_bytes"] <= 0:
                raise ValueError(f"{component_id}/{architecture}: positive artifact size is required")
            if not isinstance(artifact.get("sha256"), str) or not _SHA256.fullmatch(artifact["sha256"]):
                raise ValueError(f"{component_id}/{architecture}: SHA-256 digest is required")
            if not isinstance(artifact.get("url"), str) or not artifact["url"].startswith("https://"):
                raise ValueError(f"{component_id}/{architecture}: HTTPS artifact URL is required")

    platform = data.get("platform_components")
    if not isinstance(platform, list):
        raise ValueError("platform_components must be an array")
    platform_by_id = {item.get("id"): item for item in platform if isinstance(item, dict)}
    if set(platform_by_id) != {"mcp-python-sdk", "openai-tunnel-client"} or len(platform_by_id) != len(platform):
        raise ValueError("platform manifest must contain the MCP SDK and OpenAI tunnel-client")
    for component_id, component in platform_by_id.items():
        if component.get("status") != "candidate":
            raise ValueError(f"{component_id}: platform runtime must remain a candidate until qualified")


def component_summaries() -> list[dict[str, str]]:
    """Return fresh summary objects without copying the entire cached manifest."""
    manifest = _load_manifest(str(default_manifest_path().resolve()))
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "version": item["version"],
            "integration": item["integration"],
            "status": item["status"],
            "qualification": item["verification"]["status"],
        }
        for item in manifest["components"]
    ]
