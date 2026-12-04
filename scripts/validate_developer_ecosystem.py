#!/usr/bin/env python3
"""Validate the pinned, first-class MCP Lab Developer Ecosystem manifest."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "versions" / "developer-ecosystem.lock.json"
REQUIRED_COMPONENTS = {"beads", "openspec", "codebase-memory-mcp", "superpowers"}
REQUIRED_ARCHES = {"linux/amd64", "linux/arm64"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


def validate_manifest(data: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["manifest root must be an object"]
    if data.get("schema_version") != 1:
        errors.append("schema_version must equal 1")
    if data.get("profile") != "developer":
        errors.append("profile must equal 'developer'")

    components = data.get("components")
    if not isinstance(components, list):
        return errors + ["components must be an array"]

    by_id: dict[str, dict[str, Any]] = {}
    for index, component in enumerate(components):
        if not isinstance(component, dict):
            errors.append(f"components[{index}] must be an object")
            continue
        component_id = component.get("id")
        if not isinstance(component_id, str) or not component_id:
            errors.append(f"components[{index}].id must be non-empty text")
            continue
        if component_id in by_id:
            errors.append(f"duplicate component id: {component_id}")
        else:
            by_id[component_id] = component

    actual = set(by_id)
    missing = REQUIRED_COMPONENTS - actual
    extra = actual - REQUIRED_COMPONENTS
    if missing:
        errors.append("missing mandatory components: " + ", ".join(sorted(missing)))
    if extra:
        errors.append("unexpected components: " + ", ".join(sorted(extra)))

    for component_id, component in by_id.items():
        version = component.get("version")
        if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
            errors.append(f"{component_id}: version must be an exact semantic version")

        upstream = component.get("upstream")
        if not isinstance(upstream, dict):
            errors.append(f"{component_id}: upstream must be an object")
            continue
        repository = upstream.get("repository")
        tag = upstream.get("tag")
        if not isinstance(repository, str) or "/" not in repository:
            errors.append(f"{component_id}: upstream.repository must be owner/repository")
        if not isinstance(tag, str) or not tag.startswith("v"):
            errors.append(f"{component_id}: upstream.tag must be an exact v-prefixed tag")

        license_info = component.get("license")
        if not isinstance(license_info, dict) or license_info.get("spdx_id") != "MIT":
            errors.append(f"{component_id}: reviewed MIT license is required")

        delivery = component.get("delivery")
        if not isinstance(delivery, dict):
            errors.append(f"{component_id}: delivery must be an object")
            continue

        kind = delivery.get("kind")
        if component_id == "superpowers":
            if kind != "agent_plugin":
                errors.append("superpowers: delivery.kind must be agent_plugin")
            if delivery.get("background_service") is not False:
                errors.append("superpowers: background_service must be false")
            commit_sha = upstream.get("commit_sha")
            if not isinstance(commit_sha, str) or not COMMIT_RE.fullmatch(commit_sha):
                errors.append("superpowers: upstream.commit_sha must be an exact 40-character commit")
            if not delivery.get("skills_root") or not delivery.get("codex_plugin_manifest"):
                errors.append("superpowers: skills_root and codex_plugin_manifest are required")
            if "artifacts" in delivery:
                errors.append("superpowers: do not model an agent plugin as a runtime binary")
            continue

        if kind != "native_binary":
            errors.append(f"{component_id}: delivery.kind must be native_binary")
        if not delivery.get("executable"):
            errors.append(f"{component_id}: delivery.executable is required")
        artifacts = delivery.get("artifacts")
        if not isinstance(artifacts, dict):
            errors.append(f"{component_id}: delivery.artifacts must be an object")
            continue
        if set(artifacts) != REQUIRED_ARCHES:
            errors.append(f"{component_id}: artifacts must cover exactly linux/amd64 and linux/arm64")
        if not isinstance(repository, str) or not isinstance(tag, str):
            continue
        expected_prefix = f"https://github.com/{repository}/releases/download/{tag}/"
        for architecture in sorted(REQUIRED_ARCHES):
            artifact = artifacts.get(architecture)
            if not isinstance(artifact, dict):
                continue
            if not isinstance(artifact.get("asset"), str) or not artifact["asset"]:
                errors.append(f"{component_id}/{architecture}: asset name is required")
            if not isinstance(artifact.get("url"), str) or not artifact["url"].startswith(expected_prefix):
                errors.append(f"{component_id}/{architecture}: URL must point to the pinned upstream release")
            digest = artifact.get("sha256")
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                errors.append(f"{component_id}/{architecture}: sha256 must be 64 lowercase hex characters")
            size = artifact.get("size_bytes")
            if not isinstance(size, int) or size <= 0:
                errors.append(f"{component_id}/{architecture}: size_bytes must be a positive integer")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    args = parser.parse_args()
    try:
        data = json.loads(args.manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Developer Ecosystem manifest: FAIL: {exc}", file=sys.stderr)
        return 1
    errors = validate_manifest(data)
    if errors:
        print("Developer Ecosystem manifest: FAIL")
        for error in errors:
            print(f"- {error}")
        return 1
    print(json.dumps({
        "status": "PASS",
        "components": sorted(REQUIRED_COMPONENTS),
        "platforms": sorted(REQUIRED_ARCHES),
        "qualification": "selected; installation and end-to-end qualification remain pending"
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
