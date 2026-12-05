from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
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

    def test_bundled_components_work_with_a_fresh_state_and_no_download(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            bundle = directory / "bundle"
            state = directory / "runtime"
            bundle.mkdir()
            state.mkdir()
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)) as opener,
            ):
                pinned = install_component(bundle, "beads", system="Linux", machine="x86_64")
                with patch.dict(os.environ, {"MCP_LAB_BUNDLED_COMPONENTS_DIR": str(bundle / ".state/components")}):
                    self.assertEqual(component_install_status(state, "beads", system="Linux", machine="x86_64"), pinned)
                    self.assertEqual(install_component(state, "beads", system="Linux", machine="x86_64"), pinned)
                    inventory = component_inventory(state, system="Linux", machine="x86_64")
                    self.assertTrue(next(row for row in inventory if row["id"] == "beads")["integrity_verified"])
                    self.assertFalse((state / ".state").exists())
                    self.assertEqual(opener.call_count, 1)
                    pinned.write_bytes(b"x" * pinned.stat().st_size)
                    with self.assertRaisesRegex(ArtifactError, "SHA-256 mismatch"):
                        component_install_status(state, "beads", system="Linux", machine="x86_64")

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
                loader.reset_mock()
                status = component_install_status(
                    root, "beads", manifest_path=manifest_path,
                    system="Linux", machine="x86_64",
                )
            loader.assert_called_once_with(manifest_path)
            self.assertIsNotNone(evidence)
            self.assertEqual(evidence.binary, binary)
            self.assertEqual(status, binary)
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

    def test_concurrent_installs_share_one_verified_download(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        download_count = 0
        count_lock = threading.Lock()
        start = threading.Barrier(2)

        def delayed_download(request, timeout=60):
            nonlocal download_count
            with count_lock:
                download_count += 1
            time.sleep(0.1)
            return FakeResponse(archive)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", side_effect=delayed_download),
            ):
                def install():
                    start.wait(timeout=5)
                    return install_component(root, "beads", system="Linux", machine="x86_64")

                with ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(install)
                    second = pool.submit(install)
                    binaries = [first.result(timeout=10), second.result(timeout=10)]

            self.assertEqual(download_count, 1)
            self.assertEqual(binaries[0], binaries[1])
            self.assertTrue(binaries[0].is_file())
            self.assertEqual(
                json.loads((binaries[0].parent.parent / "install.json").read_text())["binary_sha256"],
                hashlib.sha256(binaries[0].read_bytes()).hexdigest(),
            )

    def test_symlinked_install_lock_is_rejected_before_download(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            root = Path(temporary)
            version_root = root / ".state" / "components" / "beads" / "1.3.4"
            version_root.mkdir(parents=True)
            lock_path = version_root / ".linux_amd64.install.lock"
            external_file = Path(outside) / "external"
            external_file.write_text("not a lock")
            lock_path.symlink_to(external_file)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen") as opener,
            ):
                with self.assertRaisesRegex(ArtifactError, "component installation lock"):
                    install_component(root, "beads", system="Linux", machine="x86_64")
            opener.assert_not_called()

    def test_install_lock_with_hard_link_is_rejected(self):
        from mcp_lab.artifacts import _installation_lock

        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            root = Path(temporary)
            target = root / "linux_amd64"
            lock_path = root / ".linux_amd64.install.lock"
            lock_path.touch(mode=0o600)
            os.link(lock_path, Path(outside) / "linked-lock")
            with self.assertRaisesRegex(ArtifactError, "unsafe ownership or permissions"):
                with _installation_lock(target):
                    self.fail("hard-linked install lock must be rejected")

    def test_install_lock_with_broad_permissions_is_rejected(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            version_root = root / ".state" / "components" / "beads" / "1.3.4"
            version_root.mkdir(parents=True)
            lock_path = version_root / ".linux_amd64.install.lock"
            lock_path.write_text("")
            lock_path.chmod(0o644)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen") as opener,
            ):
                with self.assertRaisesRegex(ArtifactError, "unsafe ownership or permissions"):
                    install_component(root, "beads", system="Linux", machine="x86_64")
            opener.assert_not_called()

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
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch(
                    "mcp_lab.artifacts._sha256_file",
                    side_effect=AssertionError("fast inventory must not hash installed binaries"),
                ),
            ):
                inventory = component_inventory(
                    root,
                    system="Linux",
                    machine="x86_64",
                    verify_integrity=False,
                )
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

    def test_archive_expansion_limit_includes_unselected_members(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, payload in (
                ("docs/unused.bin", b"x" * 20),
                ("docs/another.bin", b"y" * 20),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
        compressed = buffer.getvalue()
        manifest = beads_manifest(compressed)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("mcp_lab.artifacts._MAX_ARCHIVE_EXPANSION_BYTES", 32),
                patch("urllib.request.urlopen", return_value=FakeResponse(compressed)),
            ):
                with self.assertRaisesRegex(ArtifactError, "expanded size"):
                    install_component(root, "beads", system="Linux", machine="x86_64")
            version_root = root / ".state" / "components" / "beads" / "1.3.4"
            self.assertFalse((version_root / "linux_amd64").exists())
            self.assertEqual(list(version_root.glob(".install-*")), [])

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
