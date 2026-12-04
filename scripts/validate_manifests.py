#!/usr/bin/env python3
"""Validate MCP Lab's version and compatibility manifests using Python stdlib only."""
from __future__ import annotations
import json
from datetime import date
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"^v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
SHA256 = re.compile(r"^[a-f0-9]{64}$")
COMPONENT_STATES = {"active", "candidate", "hold", "excluded"}
QUALIFICATION = {"qualified", "partial", "pending", "blocked"}
COMPATIBILITY = {"pass", "partial", "pending", "hold"}


def read_json(path: Path) -> dict[str, Any]:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"{path}: duplicate JSON key {key}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"{path}: invalid JSON constant {value}")

    with path.open(encoding="utf-8") as handle:
        value = json.load(handle, object_pairs_hook=unique, parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError(f"{path}: top-level JSON value must be an object")
    return value


def valid_date(value: Any) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def validate_stack(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    required_versions = {"latest_stable", "installed", "candidate", "qualified", "production_active"}
    if set(data) != {"schema_version", "generated_at", "product", "version_states", "components"}:
        errors.append("stack.lock.json: unexpected or missing top-level fields")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        errors.append("stack.lock.json: schema_version must be 1")
    if not valid_date(data.get("generated_at")):
        errors.append("stack.lock.json: generated_at must be an ISO date")
    states = data.get("version_states")
    if not isinstance(states, list) or not all(isinstance(s, str) for s in states) or len(states) != len(required_versions) or set(states) != required_versions:
        errors.append("stack.lock.json: invalid version_states")
    product = data.get("product")
    if not isinstance(product, dict) or set(product) != {"name", "repository", "stage"} or product.get("name") != "MCP Lab" or product.get("repository") != "Joka-kun/mcp-lab" or not isinstance(product.get("stage"), str):
        errors.append("stack.lock.json: product identity mismatch")
    components = data.get("components")
    if not isinstance(components, list) or not components:
        return errors + ["stack.lock.json: components must be a non-empty array"]
    seen: set[str] = set()
    required_fields = {"id", "name", "category", "upstream", "versions", "status", "qualification", "license", "verified_at"}
    for index, item in enumerate(components):
        p = f"stack.lock.json: components[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{p} must be an object")
            continue
        if not required_fields <= set(item) <= required_fields | {"artifact"}:
            errors.append(f"{p}: unexpected or missing component fields")
        if not all(isinstance(item.get(k), str) and item[k] for k in ("name", "category")):
            errors.append(f"{p}: name and category must be nonempty strings")
        if not valid_date(item.get("verified_at")):
            errors.append(f"{p}.verified_at must be an ISO date")
        cid = item.get("id")
        if not isinstance(cid, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", cid):
            errors.append(f"{p}.id is invalid")
        elif cid in seen:
            errors.append(f"{p}.id duplicates {cid}")
        else:
            seen.add(cid)
        upstream = item.get("upstream", {})
        if (not isinstance(upstream, dict) or set(upstream) != {"repository", "tag", "release_url"}
                or not isinstance(upstream.get("repository"), str) or not upstream["repository"].startswith("https://")
                or any(upstream.get(k) is not None and not isinstance(upstream[k], str) for k in ("tag", "release_url"))):
            errors.append(f"{p}.upstream must contain repository (HTTPS), tag and release_url")
        versions = item.get("versions", {})
        if not isinstance(versions, dict) or set(versions) != required_versions:
            errors.append(f"{p}.versions must contain exactly {sorted(required_versions)}")
        else:
            for key, value in versions.items():
                if value is not None and (not isinstance(value, str) or not SEMVER.fullmatch(value)):
                    errors.append(f"{p}.versions.{key} must be a semantic version or null")
        if not isinstance(item.get("status"), str) or item["status"] not in COMPONENT_STATES:
            errors.append(f"{p}.status is invalid")
        q = item.get("qualification", {})
        if (not isinstance(q, dict) or not {"status", "evidence", "open_gates"} <= set(q) <= {"status", "evidence", "open_gates", "notes"}
                or not isinstance(q.get("status"), str) or q["status"] not in QUALIFICATION
                or ("notes" in q and not isinstance(q["notes"], str))):
            errors.append(f"{p}.qualification.status is invalid")
        elif not isinstance(q.get("evidence"), list) or not isinstance(q.get("open_gates"), list):
            errors.append(f"{p}.qualification evidence/open_gates must be arrays")
        lic = item.get("license", {})
        if (not isinstance(lic, dict) or set(lic) != {"spdx_id", "review_status"}
                or (lic.get("spdx_id") is not None and not isinstance(lic["spdx_id"], str))
                or not isinstance(lic.get("review_status"), str) or lic["review_status"] not in {"reviewed", "pending", "not_applicable"}):
            errors.append(f"{p}.license.review_status is invalid")
        artifact = item.get("artifact")
        if artifact is not None and (not isinstance(artifact, dict) or not SHA256.fullmatch(str(artifact.get("sha256", "")))):
            errors.append(f"{p}.artifact.sha256 must be a 64-character lowercase SHA-256")
        if isinstance(artifact, dict) and "sha256_by_arch" in artifact:
            digests = artifact["sha256_by_arch"]
            if not isinstance(digests, dict) or not digests or any(not isinstance(d, str) or not SHA256.fullmatch(d) for d in digests.values()):
                errors.append(f"{p}.artifact.sha256_by_arch contains invalid SHA-256 values")
            elif not isinstance(artifact.get("platform"), str) or artifact["platform"] not in digests:
                errors.append(f"{p}.artifact primary platform is missing from architecture checksums")
            elif digests[artifact["platform"]] != artifact.get("sha256"):
                errors.append(f"{p}.artifact primary SHA-256 differs from architecture checksum")
        if item.get("status") == "excluded" and isinstance(versions, dict) and versions.get("production_active") is not None:
            errors.append(f"{p}: excluded component cannot have a production_active version")
    return errors


def validate_compatibility(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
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
        if not isinstance(rule.get("status"), str) or rule["status"] not in COMPATIBILITY:
            errors.append(f"{p}.status is invalid")
        if not isinstance(rule.get("observations"), list):
            errors.append(f"{p}.observations must be an array")
    return errors


def validate_build_pins(stack: dict[str, Any], dockerfile: str) -> list[str]:
    """Cross-check recorded build identities against the executable Dockerfile."""
    errors = []
    components = {item["id"]: item for item in stack["components"]}
    try:
        python = components["python-runtime"]["artifact"]
        base = f'{python["asset"]}@sha256:{python["sha256"]}'
        if re.findall(r"^ARG PYTHON_BASE_IMAGE=(\S+)$", dockerfile, re.M) != [base]:
            errors.append("Dockerfile: Python base pin differs from stack manifest")
        for component, variable, prefix, asset_version in (
            ("openai-tunnel-client", "TUNNEL_CLIENT_VERSION", "tc", r"tunnel-client-v([^/]+)-linux-amd64\.zip"),
            ("gitleaks", "GITLEAKS_VERSION", "gl", r"gitleaks_([^/]+)_linux_x64\.tar\.gz"),
        ):
            artifact = components[component]["artifact"]
            match = re.fullmatch(asset_version, artifact["asset"])
            if not match or re.findall(rf"^ARG {variable}=(\S+)$", dockerfile, re.M) != [match.group(1)]:
                errors.append(f"Dockerfile: {component} release pin differs from stack manifest")
            for arch in ("amd64", "arm64"):
                lines = re.findall(rf"^\s*{arch}\) ([^\n]+)$", dockerfile, re.M)
                hashes = [
                    value
                    for line in lines
                    for value in re.findall(rf"\b{prefix}_sha=([a-f0-9]{{64}})\b", line)
                ]
                if hashes != [artifact["sha256_by_arch"][f"linux/{arch}"]]:
                    errors.append(f"Dockerfile: {component} {arch} checksum differs from stack manifest")
    except (KeyError, TypeError):
        errors.append("stack manifest: missing or invalid build component identity")
    return errors


def validate_all(root: Path = ROOT) -> list[str]:
    try:
        stack = read_json(root / "versions/stack.lock.json")
        compat = read_json(root / "versions/compatibility.json")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return [str(exc)]
    errors = validate_stack(stack) + validate_compatibility(compat)
    if errors:
        return errors
    try:
        dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    except OSError as exc:
        return [str(exc)]
    return validate_build_pins(stack, dockerfile)


def main() -> int:
    errors = validate_all()
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print("MCP Lab manifest validation: PASS")
    print(" - component IDs and version states")
    print(" - artifact SHA-256 values and Dockerfile pin parity")
    print(" - compatibility rule structure")
    return 0


if __name__ == "__main__":
    sys.exit(main())
