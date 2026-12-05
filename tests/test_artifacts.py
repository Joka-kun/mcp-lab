from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import components as component_module
from mcp_lab.artifacts import (
    ArtifactError,
    component_install_evidence,
    component_install_status,
    component_inventory,
    install_component,
    _existing_directory_chain,
    _installed_binary,
    _sha256_fd,
    linux_architecture,
)
from mcp_lab.components import load_manifest

ROOT = Path(__file__).resolve().parents[1]
RELEASE_URL = "https://github.com/gastownhall/beads/releases/download/v1.3.4/beads_1.3.4_linux_amd64.tar.gz"


class FakeResponse(io.BytesIO):
    def __init__(self, content: bytes, url: str = RELEASE_URL):
        super().__init__(content)
        self.url = url

    def geturl(self) -> str:
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()


def make_archive(member_name: str = "beads/bd", content: bytes = b"#!/bin/sh\necho bd 1.3.4\n") -> bytes:
    buffer = io.BytesIO()
    info = tarfile.TarInfo(member_name)
    info.size = len(content)
    info.mode = 0o755
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def beads_manifest(archive: bytes) -> dict:
    manifest = load_manifest(ROOT / "versions" / "components.lock.json")
    beads = next(item for item in manifest["components"] if item["id"] == "beads")
    artifact = beads["artifacts"]["linux/amd64"]
    artifact["name"] = "beads_1.3.4_linux_amd64.tar.gz"
    artifact["size_bytes"] = len(archive)
    artifact["sha256"] = hashlib.sha256(archive).hexdigest()
    artifact["url"] = RELEASE_URL
    return manifest


class ArtifactInstallerTests(unittest.TestCase):
    def test_artifact_module_keeps_installer_only_imports_lazy(self):
        script = """
import sys
import mcp_lab.artifacts
unexpected = {"tarfile", "tempfile", "shutil", "urllib.request"} & sys.modules.keys()
assert not unexpected, sorted(unexpected)
"""
        environment = os.environ.copy()
        source_path = str(ROOT / "src")
        environment["PYTHONPATH"] = os.pathsep.join(
            part for part in (source_path, environment.get("PYTHONPATH", "")) if part
        )
        result = subprocess.run(
            [sys.executable, "-S", "-c", script],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_platform_mapping_is_explicit(self):
        self.assertEqual(linux_architecture("Linux", "x86_64"), "linux/amd64")
        self.assertEqual(linux_architecture("Linux", "aarch64"), "linux/arm64")
        with self.assertRaises(ArtifactError):
            linux_architecture("Darwin", "arm64")
        with self.assertRaises(ArtifactError):
            linux_architecture("Linux", "riscv64")

    def test_install_verifies_digest_and_is_idempotent(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)) as opener,
            ):
                binary = install_component(root, "beads", system="Linux", machine="x86_64")
                self.assertEqual(binary.read_bytes(), b"#!/bin/sh\necho bd 1.3.4\n")
                self.assertTrue(binary.stat().st_mode & 0o111)
                self.assertTrue(binary.is_relative_to(root / ".state" / "components"))
                second = install_component(root, "beads", system="Linux", machine="x86_64")
                self.assertEqual(second, binary)
                self.assertEqual(opener.call_count, 1)
                receipt = json.loads((binary.parent.parent / "install.json").read_text(encoding="utf-8"))
                self.assertEqual(receipt["schema_version"], 2)
                self.assertEqual(receipt["binary_size_bytes"], binary.stat().st_size)
                self.assertEqual(receipt["binary_sha256"], hashlib.sha256(binary.read_bytes()).hexdigest())
                inventory = component_inventory(
                    root,
                    manifest_path=ROOT / "versions" / "components.lock.json",
                    system="Linux",
                    machine="x86_64",
                )
                beads = next(item for item in inventory if item["id"] == "beads")
                superpowers = next(item for item in inventory if item["id"] == "superpowers")
                self.assertTrue(beads["installed"])
                self.assertEqual(superpowers["installation_model"], "agent-side")

    def test_component_install_evidence_reuses_the_validated_receipt(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        manifest_path = ROOT / "versions" / "components.lock.json"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest) as loader,
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                binary = install_component(
                    root, "beads", manifest_path=manifest_path,
                    system="Linux", machine="x86_64",
                )
                loader.reset_mock()
                evidence = component_install_evidence(
                    root, "beads", manifest_path=manifest_path,
                    system="Linux", machine="x86_64",
                )
            loader.assert_called_once_with(manifest_path)
            self.assertIsNotNone(evidence)
            self.assertEqual(evidence.binary, binary)
            loader.reset_mock()
            status = component_install_status(
                root, "beads", manifest_path=manifest_path,
                system="Linux", machine="x86_64",
            )
            self.assertEqual(status, binary)
            loader.assert_called_once_with(manifest_path)
            self.assertEqual(evidence.version, "1.3.4")
            beads = next(item for item in manifest["components"] if item["id"] == "beads")
            self.assertEqual(
                evidence.artifact_sha256,
                beads["artifacts"]["linux/amd64"]["sha256"],
            )
            self.assertEqual(
                evidence.binary_sha256,
                hashlib.sha256(binary.read_bytes()).hexdigest(),
            )

    def test_fast_inventory_skips_binary_hash_and_marks_integrity_unverified(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                install_component(root, "beads", system="Linux", machine="x86_64")
            calls = []
            original_open = os.open

            def tracked_open(path, flags, *args, **kwargs):
                calls.append((path, flags))
                return original_open(path, flags, *args, **kwargs)

            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch(
                    "mcp_lab.artifacts._sha256_fd",
                    side_effect=AssertionError("fast inventory must not hash installed binaries"),
                ),
                patch("mcp_lab.artifacts.os.open", side_effect=tracked_open),
            ):
                inventory = component_inventory(
                    root,
                    system="Linux",
                    machine="x86_64",
                    verify_integrity=False,
                )
            self.assertTrue(calls[-1][1] & os.O_PATH)
            beads = next(item for item in inventory if item["id"] == "beads")
            self.assertTrue(beads["installed"])
            self.assertFalse(beads["integrity_verified"])

    def test_inventory_does_not_repeat_cached_manifest_validation(self):
        manifest_path = ROOT / "versions" / "components.lock.json"
        component_module._load_manifest.cache_clear()
        self.addCleanup(component_module._load_manifest.cache_clear)
        original = component_module.validate_manifest
        with patch.object(component_module, "validate_manifest", wraps=original) as validator:
            component_inventory(
                ROOT,
                manifest_path=manifest_path,
                system="Linux",
                machine="x86_64",
            )
        self.assertEqual(validator.call_count, 1)

    def test_installed_binary_uses_nofollow_openat_and_hashes_the_open_descriptor(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                binary = install_component(root, "beads", system="Linux", machine="x86_64")
            target = binary.parents[1]
            beads = next(item for item in manifest["components"] if item["id"] == "beads")
            artifact = beads["artifacts"]["linux/amd64"]
            calls = []
            original_open = os.open

            def counted_open(path, flags, *args, **kwargs):
                calls.append((path, flags, kwargs.get("dir_fd")))
                return original_open(path, flags, *args, **kwargs)

            with (
                patch("mcp_lab.artifacts.os.open", side_effect=counted_open),
                patch(
                    "mcp_lab.artifacts._sha256_file",
                    side_effect=AssertionError("verification must hash the already-open descriptor"),
                ),
                patch("mcp_lab.artifacts._sha256_fd", wraps=_sha256_fd) as hash_fd,
            ):
                installed = _installed_binary(
                    target, "beads", "1.3.4", "linux/amd64", artifact
                )

            self.assertIsNotNone(installed)
            self.assertEqual(installed[0], binary)
            self.assertEqual([call[0] for call in calls], [target, "bin", "install.json", "bd"])
            self.assertTrue(all(flags & os.O_NOFOLLOW for _, flags, _ in calls))
            self.assertEqual([dir_fd is None for _, _, dir_fd in calls], [True, False, False, False])
            self.assertEqual(hash_fd.call_count, 1)

    def test_symlinked_install_target_directory_is_rejected(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                binary = install_component(root, "beads", system="Linux", machine="x86_64")
            target = binary.parents[1]
            external_target = Path(outside) / "target"
            target.rename(external_target)
            target.symlink_to(external_target, target_is_directory=True)
            with patch("mcp_lab.artifacts.load_manifest", return_value=manifest):
                with self.assertRaisesRegex(ArtifactError, "symlink inside component installation"):
                    component_inventory(root, system="Linux", machine="x86_64")

    def test_symlinked_install_bin_directory_is_rejected(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                binary = install_component(root, "beads", system="Linux", machine="x86_64")
            binary_dir = binary.parent
            external_dir = Path(outside) / "bin"
            external_dir.mkdir()
            binary_dir.rename(binary_dir.with_name("bin-original"))
            binary_dir.symlink_to(external_dir, target_is_directory=True)
            with patch("mcp_lab.artifacts.load_manifest", return_value=manifest):
                with self.assertRaisesRegex(ArtifactError, "symlink inside component installation"):
                    component_inventory(root, system="Linux", machine="x86_64")

    def test_symlinked_install_receipt_is_rejected(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                binary = install_component(root, "beads", system="Linux", machine="x86_64")
            receipt = binary.parents[1] / "install.json"
            external_receipt = Path(outside) / "install.json"
            external_receipt.write_text("{}", encoding="utf-8")
            receipt.unlink()
            receipt.symlink_to(external_receipt)
            with patch("mcp_lab.artifacts.load_manifest", return_value=manifest):
                with self.assertRaisesRegex(ArtifactError, "symlink inside component installation"):
                    component_inventory(root, system="Linux", machine="x86_64")

    def test_symlinked_installed_binary_is_rejected(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                binary = install_component(root, "beads", system="Linux", machine="x86_64")
            external_binary = Path(outside) / "bd"
            external_binary.write_bytes(b"#!/bin/sh\\nexit 0\\n")
            external_binary.chmod(0o755)
            binary.unlink()
            binary.symlink_to(external_binary)
            with patch("mcp_lab.artifacts.load_manifest", return_value=manifest):
                with self.assertRaisesRegex(ArtifactError, "symlink inside component installation"):
                    component_inventory(root, system="Linux", machine="x86_64")

    def test_installed_binary_tampering_is_rejected(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                binary = install_component(root, "beads", system="Linux", machine="x86_64")
                binary.write_bytes(b"X" * binary.stat().st_size)
                with self.assertRaisesRegex(ArtifactError, "binary SHA-256 mismatch"):
                    component_inventory(root, system="Linux", machine="x86_64")

    def test_non_object_install_receipt_is_handled_as_unverified(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / ".state" / "components" / "beads" / "1.3.4" / "linux_amd64"
            binary_dir = target / "bin"
            binary_dir.mkdir(parents=True)
            binary = binary_dir / "bd"
            binary.write_bytes(b"not a trusted installation")
            binary.chmod(0o755)
            (target / "install.json").write_text("[]", encoding="utf-8")
            manifest = load_manifest(ROOT / "versions" / "components.lock.json")
            with patch("mcp_lab.artifacts.load_manifest", return_value=manifest):
                inventory = component_inventory(root, system="Linux", machine="x86_64")
            beads = next(item for item in inventory if item["id"] == "beads")
            self.assertFalse(beads["installed"])

    def test_bad_digest_does_not_create_installation(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        beads = next(item for item in manifest["components"] if item["id"] == "beads")
        beads["artifacts"]["linux/amd64"]["sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                with self.assertRaisesRegex(ArtifactError, "SHA-256"):
                    install_component(root, "beads", system="Linux", machine="x86_64")
            target = root / ".state" / "components" / "beads" / "1.3.4" / "linux_amd64"
            self.assertFalse(target.exists())

    def test_untrusted_redirect_host_is_rejected(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch(
                    "urllib.request.urlopen",
                    return_value=FakeResponse(archive, "https://evil.example/payload"),
                ),
            ):
                with self.assertRaisesRegex(ArtifactError, "untrusted host"):
                    install_component(Path(temporary), "beads", system="Linux", machine="x86_64")

    def test_archive_path_traversal_is_rejected(self):
        archive = make_archive("../../bd")
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                with self.assertRaisesRegex(ArtifactError, "unsafe member path"):
                    install_component(Path(temporary), "beads", system="Linux", machine="x86_64")

    def test_symlinked_state_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            root = Path(temporary)
            (root / ".state").symlink_to(outside, target_is_directory=True)
            archive = make_archive()
            manifest = beads_manifest(archive)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                with self.assertRaisesRegex(ArtifactError, "symlinked state"):
                    install_component(root, "beads", system="Linux", machine="x86_64")

    def test_existing_directory_chain_uses_one_lstat_per_level(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            expected = root / ".state" / "components" / "beads" / "1.3.4"
            expected.mkdir(parents=True)
            calls = []
            original_lstat = Path.lstat

            def counted_lstat(path):
                calls.append(path)
                return original_lstat(path)

            with patch.object(Path, "lstat", new=counted_lstat):
                result = _existing_directory_chain(
                    root, (".state", "components", "beads", "1.3.4")
                )

            self.assertEqual(result, expected)
            self.assertEqual(
                calls,
                [
                    root / ".state",
                    root / ".state" / "components",
                    root / ".state" / "components" / "beads",
                    expected,
                ],
            )

    def test_existing_directory_chain_returns_none_at_first_missing_level(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".state").mkdir()
            self.assertIsNone(
                _existing_directory_chain(root, (".state", "components", "beads"))
            )

    def test_existing_directory_chain_rejects_non_directory_segment(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".state").write_text("not a directory", encoding="utf-8")
            with self.assertRaisesRegex(ArtifactError, "state path is not a real directory"):
                _existing_directory_chain(root, (".state", "components"))

    def test_inventory_checks_shared_component_state_root_once_per_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_root = root / ".state"
            state_root.mkdir()
            calls = []
            original_lstat = Path.lstat

            def counted_lstat(path):
                calls.append(path)
                return original_lstat(path)

            with patch.object(Path, "lstat", new=counted_lstat):
                component_inventory(root, system="Linux", machine="x86_64")

            self.assertEqual(calls.count(state_root), 1)
            self.assertEqual(calls.count(state_root / "components"), 1)

    def test_inventory_rejects_symlinked_component_parent(self):
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            root = Path(temporary)
            (root / ".state" / "components").mkdir(parents=True)
            (root / ".state" / "components" / "beads").symlink_to(outside, target_is_directory=True)
            with patch("mcp_lab.artifacts.load_manifest", return_value=load_manifest(ROOT / "versions" / "components.lock.json")):
                with self.assertRaisesRegex(ArtifactError, "symlinked state"):
                    component_inventory(root, system="Linux", machine="x86_64")

    def test_superpowers_is_not_misrepresented_as_a_daemon_binary(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ArtifactError, "agent-side"):
                install_component(Path(temporary), "superpowers", system="Linux", machine="x86_64")


if __name__ == "__main__":
    unittest.main()
