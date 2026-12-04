#!/usr/bin/env python3
"""Build-time installer for MCP Lab's pinned native Developer profile tools."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from fetch_pinned_artifact import fetch_artifact

NATIVE_COMPONENTS = frozenset({"beads", "openspec", "codebase-memory-mcp"})
AGENT_COMPONENTS = frozenset({"superpowers"})
SUPPORTED_PLATFORMS = frozenset({"linux/amd64", "linux/arm64"})
SHA256 = re.compile(r"[0-9a-f]{64}")
SHA1 = re.compile(r"[0-9a-f]{40}")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def validate_manifest(path: Path, platform: str) -> dict:
    _require(platform in SUPPORTED_PLATFORMS, f"unsupported platform: {platform}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read Developer lock manifest: {exc}") from exc
    _require(isinstance(manifest, dict), "Developer lock manifest must be an object")
    _require(manifest.get("product") == "MCP Lab", "unexpected lock product")
    _require(manifest.get("profile") == "developer", "unexpected lock profile")
    components = manifest.get("components")
    _require(isinstance(components, list), "Developer lock manifest has no component list")
    by_id = {}
    for component in components:
        _require(isinstance(component, dict), "invalid component entry")
        component_id = component.get("id")
        _require(isinstance(component_id, str) and component_id not in by_id, "missing or duplicate component id")
        by_id[component_id] = component
    _require(set(by_id) == NATIVE_COMPONENTS | AGENT_COMPONENTS, "Developer component set differs from the required four upstreams")

    for component_id in NATIVE_COMPONENTS:
        component = by_id[component_id]
        version = component.get("version")
        delivery = component.get("delivery")
        _require(isinstance(version, str) and version, f"{component_id}: missing pinned version")
        _require(isinstance(delivery, dict), f"{component_id}: missing delivery metadata")
        _require(delivery.get("kind") == "native_binary", f"{component_id}: expected native binary")
        _require(delivery.get("install_scope") == "developer-profile-image", f"{component_id}: wrong install scope")
        executable = delivery.get("executable")
        _require(isinstance(executable, str) and executable and Path(executable).name == executable, f"{component_id}: unsafe executable name")
        verification = delivery.get("verification_argv")
        _require(isinstance(verification, list) and verification[:1] == [executable] and verification[1:] == ["--version"], f"{component_id}: invalid version verification command")
        artifacts = delivery.get("artifacts")
        _require(isinstance(artifacts, dict), f"{component_id}: missing artifact map")
        asset = artifacts.get(platform)
        _require(isinstance(asset, dict), f"{component_id}: no artifact for {platform}")
        filename = asset.get("asset")
        url = asset.get("url")
        digest = asset.get("sha256")
        size = asset.get("size_bytes")
        _require(isinstance(filename, str) and Path(filename).name == filename, f"{component_id}: unsafe artifact filename")
        _require(isinstance(url, str), f"{component_id}: missing artifact URL")
        parsed = urlsplit(url)
        _require(parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password, f"{component_id}: artifact URL must use HTTPS without credentials")
        _require(Path(parsed.path).name == filename, f"{component_id}: artifact URL filename mismatch")
        _require(isinstance(digest, str) and SHA256.fullmatch(digest), f"{component_id}: invalid artifact SHA-256")
        _require(isinstance(size, int) and not isinstance(size, bool) and size > 0, f"{component_id}: invalid artifact size")
        _require(filename.endswith(".tar.gz") or filename.endswith(".zip"), f"{component_id}: unsupported archive format")

    plugin = by_id["superpowers"]
    delivery = plugin.get("delivery")
    upstream = plugin.get("upstream")
    _require(plugin.get("version") == "7.0.2", "Superpowers version is not the reviewed pin")
    _require(isinstance(delivery, dict) and delivery.get("kind") == "agent_plugin", "Superpowers must remain an agent plugin")
    _require(delivery.get("install_scope") == "agent_native_plugin_manager", "Superpowers must use the native agent plugin manager")
    _require(delivery.get("background_service") is False, "Superpowers must not become a background service")
    _require(isinstance(upstream, dict), "Superpowers upstream pin is missing")
    _require(isinstance(upstream.get("tag_object_sha"), str) and SHA1.fullmatch(upstream["tag_object_sha"]), "Superpowers tag object SHA is invalid")
    _require(isinstance(upstream.get("commit_sha"), str) and SHA1.fullmatch(upstream["commit_sha"]), "Superpowers commit SHA is invalid")
    return manifest


def install_profile(manifest_path: Path, platform: str, output: Path) -> dict:
    manifest = validate_manifest(manifest_path, platform)
    output = Path(output)
    if output.exists():
        raise ValueError("output directory must not already exist")
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".mcp-lab-developer-", dir=output.parent))
    installed = []
    try:
        bin_dir = staging / "bin"
        bin_dir.mkdir()
        for component in manifest["components"]:
            component_id = component["id"]
            delivery = component["delivery"]
            if delivery["kind"] == "agent_plugin":
                continue
            asset = delivery["artifacts"][platform]
            filename = asset["asset"]
            archive_format = "tar.gz" if filename.endswith(".tar.gz") else "zip"
            executable = delivery["executable"]
            binary = bin_dir / executable
            fetch_artifact(asset["url"], asset["sha256"], archive_format, executable, binary)
            verification = delivery["verification_argv"]
            command = [str(binary), *verification[1:]]
            environment = {
                "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "HOME": str(staging / "home"),
                "XDG_CONFIG_HOME": str(staging / "config"),
                "XDG_DATA_HOME": str(staging / "data"),
                "XDG_STATE_HOME": str(staging / "state"),
                "LANG": "C.UTF-8",
            }
            result = subprocess.run(
                command,
                cwd=staging,
                env=environment,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            reported = (result.stdout or "") + "\n" + (result.stderr or "")
            version = component["version"]
            version_pattern = rf"(?<![0-9A-Za-z])v?{re.escape(version)}(?![0-9A-Za-z])"
            if result.returncode != 0 or re.search(version_pattern, reported) is None:
                raise RuntimeError(f"{component_id}: executable did not report pinned version {version}")
            installed.append({"id": component_id, "version": version, "executable": executable})
            print(f"verified {component_id} {version}", flush=True)

        shutil.copy2(manifest_path, staging / "developer-ecosystem.lock.json")
        os.replace(staging, output)
        return {
            "profile": "developer",
            "platform": platform,
            "installed": installed,
            "agent_plugins": [{"id": "superpowers", "version": "7.0.2", "state": "agent-managed"}],
        }
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch and verify MCP Lab's pinned Developer profile binaries.")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--platform", required=True, choices=sorted(SUPPORTED_PLATFORMS))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        install_profile(args.manifest, args.platform, args.output)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"fetch-developer-profile: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
