"""Read and validate the candidate upstream component manifest."""
from __future__ import annotations

import json
import os
import re
import sysconfig
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}")
_REQUIRED_COMPONENTS = {"beads", "openspec", "codebase-memory", "superpowers"}
_REQUIRED_LINUX_ARCHES = {"linux/amd64", "linux/arm64"}


def default_manifest_path() -> Path:
    configured = os.environ.get("MCP_LAB_COMPONENTS_MANIFEST")
    if configured:
        return Path(configured).expanduser().resolve()

    root_override = os.environ.get("MCP_LAB_ROOT")
    if root_override:
        root_manifest = Path(root_override).expanduser().resolve() / "versions" / "components.lock.json"
        if root_manifest.is_file():
            return root_manifest

    source_root = Path(__file__).resolve().parents[2]
    source_manifest = source_root / "versions" / "components.lock.json"
    if source_manifest.is_file():
        return source_manifest

    installed_data = Path(sysconfig.get_path("data"))
    installed_manifest = installed_data / "share" / "mcp-lab" / "versions" / "components.lock.json"
    if installed_manifest.is_file():
        return installed_manifest

    # Return the expected source path so load_manifest can raise one concise,
    # actionable error if neither source nor installed package data is present.
    return source_manifest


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
    if any(not isinstance(item, dict) for item in components):
        raise ValueError("each component must be an object")
    component_ids = [item.get("id") for item in components]
    if any(not isinstance(component_id, str) or not component_id for component_id in component_ids):
        raise ValueError("each component must have a non-empty string id")
    if len(set(component_ids)) != len(component_ids) or set(component_ids) != _REQUIRED_COMPONENTS:
        raise ValueError("manifest must contain exactly the four mandatory Developer Ecosystem components")
    by_id = {item["id"]: item for item in components}

    for component_id, component in by_id.items():
        # component_summaries reads these keys; validate them at the boundary
        # so a passing manifest can never produce a KeyError downstream.
        name = component.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{component_id}: component must have a non-empty string name")
        integration = component.get("integration")
        if not isinstance(integration, str) or not integration.strip():
            raise ValueError(f"{component_id}: component must declare a non-empty integration")
        version = component.get("version")
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise ValueError(f"{component_id}: component version must be a safe non-empty string")
        if component.get("status") != "candidate":
            raise ValueError(f"{component_id}: unverified components must remain candidates")
        verification = component.get("verification")
        if not isinstance(verification, dict):
            raise ValueError(f"{component_id}: qualification must be an object")
        qualification = verification.get("status")
        if not isinstance(qualification, str) or qualification not in {"pending", "partial", "qualified"}:
            raise ValueError(f"{component_id}: qualification status must be pending, partial or qualified")
        required = verification.get("required")
        if not isinstance(required, list) or any(
            not isinstance(item, str) or not item.strip() for item in required
        ):
            raise ValueError(f"{component_id}: remaining native checks must be an array of non-empty strings")
        evidence = verification.get("evidence", [])
        if not isinstance(evidence, list) or any(
            not isinstance(item, str) or not item.strip() for item in evidence
        ):
            raise ValueError(f"{component_id}: qualification evidence must be an array of non-empty strings")
        if qualification == "pending" and not required:
            raise ValueError(f"{component_id}: pending qualification must list remaining native checks")
        if qualification == "partial" and (not evidence or not required):
            raise ValueError(f"{component_id}: partial qualification requires evidence and remaining native checks")
        if qualification == "qualified" and (not evidence or required):
            raise ValueError(f"{component_id}: qualified components require evidence and no remaining native checks")
        artifacts = component.get("artifacts")
        if component_id == "superpowers":
            if not isinstance(component.get("commit"), str) or not re.fullmatch(r"[0-9a-f]{40}", component["commit"]):
                raise ValueError("superpowers must pin an exact Git commit")
            skills = component.get("skills")
            if not isinstance(skills, list) or not skills:
                raise ValueError("superpowers must declare its pinned skill bundle")
            skill_ids: list[str] = []
            for skill in skills:
                if not isinstance(skill, dict):
                    raise ValueError("each Superpowers skill pin must be an object")
                skill_id = skill.get("id")
                expected_path = f"_vendor/superpowers/skills/{skill_id}/SKILL.md"
                if (
                    not isinstance(skill_id, str)
                    or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", skill_id)
                    or skill.get("path") != expected_path
                    or not isinstance(skill.get("blob_sha"), str)
                    or not re.fullmatch(r"[0-9a-f]{40}", skill["blob_sha"])
                ):
                    raise ValueError("Superpowers skill pins require a safe ID, package-relative path and Git blob SHA")
                skill_ids.append(skill_id)
            if len(set(skill_ids)) != len(skill_ids):
                raise ValueError("Superpowers skill IDs must be unique")
            continue
        _validate_artifact_map(component_id, artifacts)
        catalog = component.get("version_catalog")
        if not isinstance(catalog, dict) or not catalog:
            raise ValueError(f"{component_id}: version catalog must be a non-empty object")
        if component["version"] not in catalog:
            raise ValueError(f"{component_id}: current version must be in version catalog")
        if catalog[component["version"]] != artifacts:
            raise ValueError(f"{component_id}: current artifacts must match the version catalog")
        for version, catalog_artifacts in catalog.items():
            if not isinstance(version, str) or not _VERSION.fullmatch(version):
                raise ValueError(f"{component_id}: version catalog contains an invalid version")
            _validate_artifact_map(component_id, catalog_artifacts, version=version)

    platform = data.get("platform_components")
    if not isinstance(platform, list):
        raise ValueError("platform_components must be an array")
    if any(not isinstance(item, dict) for item in platform):
        raise ValueError("each platform component must be an object")
    platform_ids = [item.get("id") for item in platform]
    if any(not isinstance(component_id, str) or not component_id for component_id in platform_ids):
        raise ValueError("each platform component must have a non-empty string id")
    if len(set(platform_ids)) != len(platform_ids) or set(platform_ids) != {
        "mcp-python-sdk", "openai-tunnel-client"
    }:
        raise ValueError("platform manifest must contain the MCP SDK and OpenAI tunnel-client")
    for component in platform:
        component_id = component["id"]
        if component.get("status") != "candidate":
            raise ValueError(f"{component_id}: platform runtime must remain a candidate until qualified")


def _validate_artifact_map(component_id: str, artifacts: Any, *, version: str | None = None) -> None:
    label = f"{component_id}/{version}" if version else component_id
    if not isinstance(artifacts, dict) or set(artifacts) != _REQUIRED_LINUX_ARCHES:
        raise ValueError(f"{label}: both Linux architectures must be pinned")
    for architecture, artifact in artifacts.items():
        if not isinstance(artifact, dict):
            raise ValueError(f"{label}/{architecture}: artifact must be an object")
        if not isinstance(artifact.get("name"), str) or not artifact["name"]:
            raise ValueError(f"{label}/{architecture}: artifact name is required")
        if type(artifact.get("size_bytes")) is not int or artifact["size_bytes"] <= 0:
            raise ValueError(f"{label}/{architecture}: positive artifact size is required")
        if not isinstance(artifact.get("sha256"), str) or not _SHA256.fullmatch(artifact["sha256"]):
            raise ValueError(f"{label}/{architecture}: SHA-256 digest is required")
        if not isinstance(artifact.get("url"), str) or not artifact["url"].startswith("https://"):
            raise ValueError(f"{label}/{architecture}: HTTPS artifact URL is required")


def trusted_component_artifacts(component: dict[str, Any], version: str) -> dict[str, Any] | None:
    """Return architecture pins only when this version is present in the trusted manifest."""
    if not isinstance(version, str):
        return None
    catalog = component.get("version_catalog")
    if not isinstance(catalog, dict):
        return component.get("artifacts") if version == component.get("version") else None
    artifacts = catalog.get(version)
    return artifacts if isinstance(artifacts, dict) else None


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
