from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "apps" / "control-plane" / "src"))

import fetch_developer_profile as fetcher
from mcp_lab_control import cli


class DeveloperArtifactTests(unittest.TestCase):
    def setUp(self):
        self.manifest_path = ROOT / "versions" / "developer-ecosystem.lock.json"
        self.manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def test_manifest_has_three_native_binaries_and_one_agent_plugin(self):
        manifest = fetcher.validate_manifest(self.manifest_path, "linux/amd64")
        ids = {item["id"] for item in manifest["components"]}
        self.assertEqual(ids, {"beads", "openspec", "codebase-memory-mcp", "superpowers"})

    def test_installs_only_native_binaries_and_checks_reported_versions(self):
        versions = {item["id"]: item["version"] for item in self.manifest["components"]}
        executable_ids = {
            item["delivery"]["executable"]: item["id"]
            for item in self.manifest["components"]
            if item["delivery"]["kind"] == "native_binary"
        }
        calls = []

        def fake_fetch(url, sha256, archive_format, member, output):
            calls.append((url, sha256, archive_format, member))
            output = Path(output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"test-binary")
            output.chmod(0o755)

        def fake_run(command, **kwargs):
            executable = Path(command[0]).name
            component_id = executable_ids[executable]
            return subprocess.CompletedProcess(command, 0, f"{executable} {versions[component_id]}", "")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "developer"
            with patch.object(fetcher, "fetch_artifact", side_effect=fake_fetch), patch.object(fetcher.subprocess, "run", side_effect=fake_run):
                report = fetcher.install_profile(self.manifest_path, "linux/amd64", output)
            self.assertEqual(len(calls), 3)
            self.assertEqual({item["id"] for item in report["installed"]}, {"beads", "openspec", "codebase-memory-mcp"})
            self.assertEqual(report["agent_plugins"], [{"id": "superpowers", "version": "7.0.2", "state": "agent-managed"}])
            self.assertTrue((output / "developer-ecosystem.lock.json").is_file())
            self.assertTrue((output / "bin" / "bd").is_file())
            self.assertTrue((output / "bin" / "openspec").is_file())
            self.assertTrue((output / "bin" / "codebase-memory-mcp").is_file())

    def test_selects_architecture_specific_hashes(self):
        manifest = fetcher.validate_manifest(self.manifest_path, "linux/arm64")
        beads = next(item for item in manifest["components"] if item["id"] == "beads")
        self.assertIn("linux_arm64", beads["delivery"]["artifacts"]["linux/arm64"]["asset"])
        self.assertEqual(beads["delivery"]["artifacts"]["linux/arm64"]["sha256"], "f4ee6eb3ec79bb2d7eb9d717c73efbcb6fa763cc70f726b4d055b72afdd68ad5")

    def test_rejects_unsupported_platform_before_download(self):
        with self.assertRaisesRegex(ValueError, "unsupported platform"):
            fetcher.validate_manifest(self.manifest_path, "linux/386")

    def test_rejects_version_mismatch_and_leaves_no_partial_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "developer"

            def fake_fetch(url, sha256, archive_format, member, target):
                target = Path(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"test-binary")
                target.chmod(0o755)

            with patch.object(fetcher, "fetch_artifact", side_effect=fake_fetch), patch.object(
                fetcher.subprocess, "run",
                return_value=subprocess.CompletedProcess(["binary", "--version"], 0, "wrong-version", ""),
            ):
                with self.assertRaisesRegex(RuntimeError, "did not report pinned version"):
                    fetcher.install_profile(self.manifest_path, "linux/amd64", output)
            self.assertFalse(output.exists())


class DeveloperStatusTests(unittest.TestCase):
    def setUp(self):
        self.manifest = ROOT / "versions" / "developer-ecosystem.lock.json"

    def test_status_reports_native_tools_and_agent_managed_superpowers(self):
        with patch.dict(os.environ, {"MCP_LAB_DEVELOPER_MANIFEST": str(self.manifest)}), patch.object(
            cli.shutil, "which", side_effect=lambda name: f"/opt/mcp-lab/developer/bin/{name}"
        ), patch.object(
            cli.subprocess, "run",
            side_effect=lambda command, **kwargs: subprocess.CompletedProcess(
                command, 0, f"{Path(command[0]).name} " + next(
                    item["version"] for item in json.loads(self.manifest.read_text())["components"]
                    if item.get("delivery", {}).get("executable") == Path(command[0]).name
                ), ""
            ),
        ):
            output = StringIO()
            with redirect_stdout(output):
                result = cli._developer_status(argparse.Namespace(developer_action="status"))
        report = json.loads(output.getvalue())
        self.assertEqual(result, 0)
        self.assertEqual(report["profile_image_status"], "ready")
        self.assertEqual({item["id"] for item in report["native_tools"]}, {"beads", "openspec", "codebase-memory-mcp"})
        self.assertEqual(report["agent_plugins"][0]["state"], "agent-managed-not-checked")

    def test_verify_fails_when_a_native_tool_is_missing(self):
        with patch.dict(os.environ, {"MCP_LAB_DEVELOPER_MANIFEST": str(self.manifest)}), patch.object(
            cli.shutil, "which", side_effect=lambda name: None if name == "bd" else f"/bin/{name}"
        ), patch.object(
            cli.subprocess, "run",
            return_value=subprocess.CompletedProcess(["tool", "--version"], 0, "0.12.1", ""),
        ):
            output = StringIO()
            with redirect_stdout(output):
                result = cli._developer_status(argparse.Namespace(developer_action="verify"))
        self.assertEqual(result, 1)
        self.assertEqual(json.loads(output.getvalue())["profile_image_status"], "incomplete")

    def test_missing_manifest_is_reported_without_creating_state(self):
        with patch.dict(os.environ, {"MCP_LAB_DEVELOPER_MANIFEST": "/definitely/missing/developer-manifest.json"}):
            with self.assertRaisesRegex(cli.ConfigError, "Developer profile manifest is missing"):
                cli._developer_status(argparse.Namespace(developer_action="status"))


if __name__ == "__main__":
    unittest.main()
