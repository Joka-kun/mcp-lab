#!/usr/bin/env python3
"""Validate MCP Lab's version, compatibility, configuration and workflow locks using stdlib."""
from __future__ import annotations
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"^v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
SHA256 = re.compile(r"^[a-f0-9]{64}$")
SHA1 = re.compile(r"^[a-f0-9]{40}$")
ACTION_USE = re.compile(r"^\s*uses:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)@([^\s#]+)", re.MULTILINE)
COMPONENT_STATES = {"active", "candidate", "hold", "excluded"}
QUALIFICATION = {"qualified", "partial", "pending", "blocked"}
COMPATIBILITY = {"pass", "partial", "pending", "hold"}
TUNNEL_ID = re.compile(r"^tunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}$")
PROFILE_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
PRINCIPAL_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
BACKEND_ID = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
TOOL_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
UPSTREAM_TOOL_NAME = re.compile(r"^[a-zA-Z0-9_.-]{1,128}$")
PERMISSION = re.compile(r"^[a-z][a-z0-9-]*(?::[a-z][a-z0-9-]*){1,4}$")
ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")
SECRET_ENV = re.compile(r"(?:TOKEN|KEY|SECRET|PASSWORD|CREDENTIALS?)$")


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


def validate_mcp_lab_schema(schema: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
        errors.append("mcp-lab-config.schema.json: expected JSON Schema draft 2020-12")
    if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
        errors.append("mcp-lab-config.schema.json: root must be a closed object")
    required = set(schema.get("required", []))
    if required != {"schema_version", "tunnel", "gateway", "agents"}:
        errors.append("mcp-lab-config.schema.json: root required fields are incomplete")
    defs = schema.get("$defs", {})
    if not {"backend", "tool_contract", "route"}.issubset(defs):
        errors.append("mcp-lab-config.schema.json: backend, tool_contract and route definitions are required")
    return errors


def validate_mcp_lab_config(data: dict[str, Any]) -> list[str]:
    """Validate the semantic safety invariants of an MCP Lab config example."""
    errors: list[str] = []
    if data.get("schema_version") != 1:
        errors.append("mcp-lab config: schema_version must be 1")

    tunnel = data.get("tunnel")
    if not isinstance(tunnel, dict):
        return errors + ["mcp-lab config: tunnel must be an object"]
    if not isinstance(tunnel.get("profile"), str) or not PROFILE_ID.fullmatch(tunnel["profile"]):
        errors.append("mcp-lab config: tunnel.profile is invalid")
    if not isinstance(tunnel.get("tunnel_id"), str) or not TUNNEL_ID.fullmatch(tunnel["tunnel_id"]):
        errors.append("mcp-lab config: tunnel.tunnel_id is invalid")
    key_ref = tunnel.get("runtime_api_key_ref")
    if not isinstance(key_ref, str) or not (
        re.fullmatch(r"env:[A-Z_][A-Z0-9_]*", key_ref)
        or (key_ref.startswith("file:/") and not any(ch.isspace() for ch in key_ref))
    ):
        errors.append("mcp-lab config: runtime_api_key_ref must be env:NAME or file:/absolute/path")

    gateway = data.get("gateway")
    if not isinstance(gateway, dict):
        return errors + ["mcp-lab config: gateway must be an object"]
    backends = gateway.get("backends")
    if not isinstance(backends, list) or not backends:
        return errors + ["mcp-lab config: gateway.backends must be a non-empty array"]
    backend_ids: set[str] = set()
    for index, backend in enumerate(backends):
        p = f"mcp-lab config: gateway.backends[{index}]"
        if not isinstance(backend, dict):
            errors.append(f"{p} must be an object")
            continue
        backend_id = backend.get("id")
        if not isinstance(backend_id, str) or not BACKEND_ID.fullmatch(backend_id):
            errors.append(f"{p}.id is invalid")
        elif backend_id in backend_ids:
            errors.append(f"{p}.id is duplicated")
        else:
            backend_ids.add(backend_id)
        transport = backend.get("transport")
        if transport == "stdio":
            command = backend.get("command")
            if not isinstance(command, list) or not command or any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in command):
                errors.append(f"{p}.command must be a non-empty argv array")
            if "url" in backend:
                errors.append(f"{p}: stdio backend cannot define url")
        elif transport == "streamable-http":
            if "command" in backend:
                errors.append(f"{p}: HTTP backend cannot define command")
            url = backend.get("url")
            try:
                parsed = urlsplit(url) if isinstance(url, str) else None
                if parsed is None or parsed.scheme not in {"https", "http"} or not parsed.hostname:
                    raise ValueError("absolute HTTP(S) URL required")
                if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
                    raise ValueError("credentials, query and fragment are forbidden")
                if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
                    raise ValueError("plain HTTP must be loopback")
                _ = parsed.port
            except ValueError as exc:
                errors.append(f"{p}.url is unsafe or malformed: {exc}")
        else:
            errors.append(f"{p}.transport must be stdio or streamable-http")

        env_allowlist = backend.get("env_allowlist", [])
        if not isinstance(env_allowlist, list) or any(not isinstance(name, str) for name in env_allowlist):
            errors.append(f"{p}.env_allowlist must be an array of variable names")
        else:
            if len(set(env_allowlist)) != len(env_allowlist):
                errors.append(f"{p}.env_allowlist contains duplicates")
            for name in env_allowlist:
                if not ENV_NAME.fullmatch(name):
                    errors.append(f"{p}.env_allowlist contains an invalid variable name")
                elif name.startswith(("OPENAI_", "CONTROL_PLANE_", "TUNNEL_CLIENT_", "AWS_", "GITHUB_", "SSH_")) or SECRET_ENV.search(name):
                    errors.append(f"{p}.env_allowlist contains a secret-bearing variable")

    routes = gateway.get("routes")
    if not isinstance(routes, list):
        errors.append("mcp-lab config: gateway.routes must be an array")
        routes = []
    public_names: set[str] = set()
    for index, route in enumerate(routes):
        p = f"mcp-lab config: gateway.routes[{index}]"
        if not isinstance(route, dict):
            errors.append(f"{p} must be an object")
            continue
        contract = route.get("contract")
        if not isinstance(contract, dict):
            errors.append(f"{p}.contract must be an object")
            continue
        name = contract.get("name")
        if not isinstance(name, str) or not TOOL_NAME.fullmatch(name):
            errors.append(f"{p}.contract.name is invalid")
        elif name in public_names:
            errors.append(f"{p}.contract.name is duplicated")
        else:
            public_names.add(name)
        if not isinstance(contract.get("description"), str) or not contract["description"].strip():
            errors.append(f"{p}.contract.description is required")
        if not isinstance(contract.get("permission"), str) or not PERMISSION.fullmatch(contract["permission"]):
            errors.append(f"{p}.contract.permission is invalid")
        schema = contract.get("input_schema")
        if not isinstance(schema, dict) or schema.get("type") != "object" or schema.get("additionalProperties") is not False:
            errors.append(f"{p}.contract.input_schema must be a closed object schema")
        backend_ref = route.get("backend_id")
        if not isinstance(backend_ref, str) or backend_ref not in backend_ids:
            errors.append(f"{p}.backend_id references an unknown backend")
        if not isinstance(route.get("upstream_name"), str) or not UPSTREAM_TOOL_NAME.fullmatch(route["upstream_name"]):
            errors.append(f"{p}.upstream_name is invalid")

    agents = data.get("agents")
    if not isinstance(agents, dict):
        errors.append("mcp-lab config: agents must be an object")
    else:
        if agents.get("default_policy") != "deny":
            errors.append("mcp-lab config: agents.default_policy must be deny")
        transports = agents.get("transports")
        if not isinstance(transports, list) or not transports or any(
            not isinstance(item, str) or item not in {"stdio", "streamable-http"} for item in transports
        ):
            errors.append("mcp-lab config: agents.transports must contain supported transports")
        http = agents.get("http")
        if not isinstance(http, dict):
            errors.append("mcp-lab config: agents.http must be an object")
        elif http.get("host") not in {"127.0.0.1", "::1", "localhost"}:
            errors.append("mcp-lab config: agents.http must bind to loopback")
        principals = agents.get("principals")
        if not isinstance(principals, dict) or not principals:
            errors.append("mcp-lab config: agents.principals must define at least one principal")
        else:
            for required_subject in ("openai-tunnel", "local-agent"):
                if required_subject not in principals:
                    errors.append(f"mcp-lab config: agents.principals must define {required_subject}")
            for subject, grants in principals.items():
                if not isinstance(subject, str) or not PRINCIPAL_ID.fullmatch(subject):
                    errors.append("mcp-lab config: agents.principals contains an invalid subject")
                if not isinstance(grants, list) or any(not isinstance(grant, str) for grant in grants):
                    errors.append(f"mcp-lab config: grants for {subject} must be an array of capability strings")
                    continue
                if len(set(grants)) != len(grants):
                    errors.append(f"mcp-lab config: grants for {subject} contain duplicates")
                for grant in grants:
                    if not PERMISSION.fullmatch(grant):
                        errors.append(f"mcp-lab config: invalid capability grant for {subject}")
    return errors


def validate_all(root: Path = ROOT) -> list[str]:
    try:
        stack = read_json(root / "versions/stack.lock.json")
        compat = read_json(root / "versions/compatibility.json")
        actions = read_json(root / "versions/actions.lock.json")
        schema = read_json(root / "schemas/stack-lock.schema.json")
        mcp_schema = read_json(root / "schemas/mcp-lab-config.schema.json")
        mcp_example = read_json(root / "schemas/examples/mcp-lab.example.json")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return [str(exc)]
    errors = []
    if not str(schema.get("$schema", "")).startswith("https://json-schema.org/"):
        errors.append("stack-lock.schema.json: missing JSON Schema dialect")
    errors.extend(validate_stack(stack))
    errors.extend(validate_compatibility(compat))
    errors.extend(validate_mcp_lab_schema(mcp_schema))
    errors.extend(validate_mcp_lab_config(mcp_example))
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
    print(" - MCP Lab tunnel/backend/agent config invariants")
    print(" - full-SHA GitHub Action pins")
    return 0


if __name__ == "__main__":
    sys.exit(main())
