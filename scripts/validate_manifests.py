#!/usr/bin/env python3
"""Validate MCP Lab's version and compatibility manifests using Python stdlib only."""
from __future__ import annotations
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"^v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
SHA256 = re.compile(r"^[a-f0-9]{64}$")
SHA1 = re.compile(r"^[a-f0-9]{40}$")
ACTION_USE = re.compile(r"^\s*uses:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)@([^\s#]+)", re.MULTILINE)
COMPONENT_STATES = {"active", "candidate", "hold", "excluded"}
QUALIFICATION = {"qualified", "partial", "pending", "blocked"}
COMPATIBILITY = {"pass", "partial", "pending", "hold"}


def read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"{path}: top-level JSON value must be an object")
    return value


def validate_stack(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if data.get("schema_version") != 1:
        errors.append("stack.lock.json: schema_version must be 1")
    product = data.get("product", {})
    if product.get("name") != "MCP Lab" or product.get("repository") != "Joka-kun/mcp-lab":
        errors.append("stack.lock.json: product identity mismatch")
    components = data.get("components")
    if not isinstance(components, list) or not components:
        return errors + ["stack.lock.json: components must be a non-empty array"]
    seen: set[str] = set()
    required_versions = {"latest_stable", "installed", "candidate", "qualified", "production_active"}
    for index, item in enumerate(components):
        p = f"stack.lock.json: components[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{p} must be an object")
            continue
        cid = item.get("id")
        if not isinstance(cid, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", cid):
            errors.append(f"{p}.id is invalid")
        elif cid in seen:
            errors.append(f"{p}.id duplicates {cid}")
        else:
            seen.add(cid)
        upstream = item.get("upstream", {})
        if not isinstance(upstream, dict) or not str(upstream.get("repository", "")).startswith("https://"):
            errors.append(f"{p}.upstream.repository must be HTTPS")
        versions = item.get("versions", {})
        if not isinstance(versions, dict) or set(versions) != required_versions:
            errors.append(f"{p}.versions must contain exactly {sorted(required_versions)}")
        else:
            for key, value in versions.items():
                if value is not None and (not isinstance(value, str) or not SEMVER.fullmatch(value)):
                    errors.append(f"{p}.versions.{key} must be a semantic version or null")
        if item.get("status") not in COMPONENT_STATES:
            errors.append(f"{p}.status is invalid")
        q = item.get("qualification", {})
        if not isinstance(q, dict) or q.get("status") not in QUALIFICATION:
            errors.append(f"{p}.qualification.status is invalid")
        elif not isinstance(q.get("evidence"), list) or not isinstance(q.get("open_gates"), list):
            errors.append(f"{p}.qualification evidence/open_gates must be arrays")
        lic = item.get("license", {})
        if not isinstance(lic, dict) or lic.get("review_status") not in {"reviewed", "pending", "not_applicable"}:
            errors.append(f"{p}.license.review_status is invalid")
        artifact = item.get("artifact")
        if artifact is not None and (not isinstance(artifact, dict) or not SHA256.fullmatch(str(artifact.get("sha256", "")))):
            errors.append(f"{p}.artifact.sha256 must be a 64-character lowercase SHA-256")
        if item.get("status") == "excluded" and versions.get("production_active") is not None:
            errors.append(f"{p}: excluded component cannot have a production_active version")
    return errors


def validate_compatibility(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if data.get("schema_version") != 1:
        errors.append("compatibility.json: schema_version must be 1")
    rules = data.get("rules")
    if not isinstance(rules, list):
        return errors + ["compatibility.json: rules must be an array"]
    seen: set[str] = set()
    for i, rule in enumerate(rules):
        p = f"compatibility.json: rules[{i}]"
        if not isinstance(rule, dict):
            errors.append(f"{p} must be an object")
            continue
        rid = rule.get("id")
        if not isinstance(rid, str) or rid in seen:
            errors.append(f"{p}.id is missing or duplicated")
        else:
            seen.add(rid)
        if rule.get("status") not in COMPATIBILITY:
            errors.append(f"{p}.status is invalid")
        if not isinstance(rule.get("observations"), list):
            errors.append(f"{p}.observations must be an array")
    return errors


def validate_actions(data: dict[str, Any], workflow_paths: list[Path]) -> list[str]:
    errors: list[str] = []
    pinned: dict[str, str] = {}
    for i, action in enumerate(data.get("actions", [])):
        name, commit = action.get("uses"), action.get("commit")
        if not isinstance(name, str) or not isinstance(commit, str) or not SHA1.fullmatch(commit):
            errors.append(f"actions.lock.json: actions[{i}] must have a full 40-character commit SHA")
            continue
        if name in pinned:
            errors.append(f"actions.lock.json: duplicate action {name}")
        pinned[name] = commit
    for path in workflow_paths:
        for name, ref in ACTION_USE.findall(path.read_text(encoding="utf-8")):
            if not SHA1.fullmatch(ref):
                errors.append(f"{path}: {name} must be pinned to a full commit SHA")
            elif pinned.get(name) != ref:
                errors.append(f"{path}: {name}@{ref} does not match actions.lock.json")
    return errors


def validate_all(root: Path = ROOT) -> list[str]:
    try:
        stack = read_json(root / "versions/stack.lock.json")
        compat = read_json(root / "versions/compatibility.json")
        actions = read_json(root / "versions/actions.lock.json")
        schema = read_json(root / "schemas/stack-lock.schema.json")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return [str(exc)]
    errors = []
    if not str(schema.get("$schema", "")).startswith("https://json-schema.org/"):
        errors.append("stack-lock.schema.json: missing JSON Schema dialect")
    errors.extend(validate_stack(stack))
    errors.extend(validate_compatibility(compat))
    workflows = sorted((root / ".github/workflows").glob("*.yml")) + sorted((root / ".github/workflows").glob("*.yaml"))
    errors.extend(validate_actions(actions, workflows))
    return errors


def main() -> int:
    errors = validate_all()
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print("MCP Lab manifest validation: PASS")
    print(" - component IDs and version states")
    print(" - artifact SHA-256 values")
    print(" - compatibility rule structure")
    print(" - full-SHA GitHub Action pins")
    return 0


if __name__ == "__main__":
    sys.exit(main())
