from __future__ import annotations

import hashlib
import json
import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import components as component_module

from mcp_lab.artifacts import ArtifactError, component_inventory, install_component, linux_architecture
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


def make_archive_with_members(members: tuple[tuple[str, bytes], ...]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in members:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


class ArtifactInstallerTests(unittest.TestCase):
    def test_release_url_rejects_query_fragment_userinfo_and_nonstandard_port(self):
        archive = make_archive()
        invalid_urls = (
            f"https://user@github.com{RELEASE_URL.removeprefix('https://github.com')}",
            f"https://github.com:444{RELEASE_URL.removeprefix('https://github.com')}",
            f"{RELEASE_URL}?token=unexpected",
            f"{RELEASE_URL}#fragment",
        )
        for url in invalid_urls:
            with self.subTest(url=url), tempfile.TemporaryDirectory() as temporary:
                manifest = beads_manifest(archive)
                beads = next(item for item in manifest["components"] if item["id"] == "beads")
                beads["artifacts"]["linux/amd64"]["url"] = url
                with (
                    patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                    patch("mcp_lab.artifacts.urlopen") as opener,
                ):
                    with self.assertRaisesRegex(ArtifactError, "official HTTPS"):
                        install_component(Path(temporary), "beads", system="Linux", machine="x86_64")
                opener.assert_not_called()

    def test_release_url_rejects_malformed_port(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        beads = next(item for item in manifest["components"] if item["id"] == "beads")
        beads["artifacts"]["linux/amd64"]["url"] = RELEASE_URL.replace(
            "github.com", "github.com:invalid"
        )
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("mcp_lab.artifacts.urlopen") as opener,
            ):
                with self.assertRaisesRegex(ArtifactError, "invalid port"):
                    install_component(Path(temporary), "beads", system="Linux", machine="x86_64")
            opener.assert_not_called()

    def test_redirect_must_remain_https_on_default_port(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        insecure_redirects = (
            "http://release-assets.githubusercontent.com/asset",
            "https://release-assets.githubusercontent.com:444/asset",
            "https://user@release-assets.githubusercontent.com/asset",
        )
        for redirect in insecure_redirects:
            with self.subTest(redirect=redirect), tempfile.TemporaryDirectory() as temporary:
                with (
                    patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                    patch(
                        "mcp_lab.artifacts.urlopen",
                        return_value=FakeResponse(archive, redirect),
                    ),
                ):
                    with self.assertRaisesRegex(ArtifactError, "insecure HTTPS URL"):
                        install_component(Path(temporary), "beads", system="Linux", machine="x86_64")

    def test_archive_expanded_size_is_bounded_before_extraction(self):
        archive = make_archive_with_members((
            ("beads/bd", b"0123456789"),
            ("unrelated/large-member", b"12345"),
        ))
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("mcp_lab.artifacts.urlopen", return_value=FakeResponse(archive)),
                patch("mcp_lab.artifacts._MAX_UNPACKED_ARCHIVE_BYTES", 10),
            ):
                with self.assertRaisesRegex(ArtifactError, "expanded size"):
                    install_component(root, "beads", system="Linux", machine="x86_64")
            target = root / ".state" / "components" / "beads" / "1.3.4" / "linux_amd64"
            self.assertFalse(target.exists())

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
                patch("mcp_lab.artifacts.urlopen", return_value=FakeResponse(archive)) as opener,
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

    def test_concurrent_installs_share_one_verified_candidate(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from mcp_lab import artifacts as artifact_module

        archive = make_archive()
        manifest = beads_manifest(archive)
        download_started = Event()
        release_download = Event()
        second_waiting_for_lock = Event()
        lock_calls = 0
        original_download = artifact_module._download_verified
        original_lock = artifact_module._component_install_lock

        def slow_download(*args, **kwargs):
            download_started.set()
            if not release_download.wait(5):
                raise TimeoutError("test did not release the first installer")
            return original_download(*args, **kwargs)

        def observed_lock(*args, **kwargs):
            nonlocal lock_calls
            lock_calls += 1
            if lock_calls == 2:
                second_waiting_for_lock.set()
            return original_lock(*args, **kwargs)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("mcp_lab.artifacts.urlopen", return_value=FakeResponse(archive)) as opener,
                patch("mcp_lab.artifacts._download_verified", side_effect=slow_download) as download,
                patch("mcp_lab.artifacts._component_install_lock", side_effect=observed_lock),
            ):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(
                        install_component, root, "beads", system="Linux", machine="x86_64"
                    )
                    self.assertTrue(download_started.wait(5))
                    second = pool.submit(
                        install_component, root, "beads", system="Linux", machine="x86_64"
                    )
                    try:
                        self.assertTrue(second_waiting_for_lock.wait(5))
                    finally:
                        release_download.set()
                    first_binary = first.result(timeout=10)
                    second_binary = second.result(timeout=10)

            self.assertEqual(first_binary, second_binary)
            self.assertEqual(download.call_count, 1)
            opener.assert_called_once()

    def test_component_install_lock_rejects_symlink(self):
        from mcp_lab.artifacts import _component_install_lock

        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            version_root = Path(temporary)
            lock_path = version_root / ".install-linux_amd64.lock"
            lock_path.symlink_to(Path(outside) / "outside-lock")
            with self.assertRaisesRegex(ArtifactError, "securely open"):
                with _component_install_lock(version_root, "linux/amd64"):
                    self.fail("symlinked install lock must not be opened")

    def test_fast_inventory_skips_binary_hash_and_marks_integrity_unverified(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("mcp_lab.artifacts.urlopen", return_value=FakeResponse(archive)),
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
                patch("mcp_lab.artifacts.urlopen", return_value=FakeResponse(archive)),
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
                patch("mcp_lab.artifacts.urlopen", return_value=FakeResponse(archive)),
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
                    "mcp_lab.artifacts.urlopen",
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
                patch("mcp_lab.artifacts.urlopen", return_value=FakeResponse(archive)),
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
                patch("mcp_lab.artifacts.urlopen", return_value=FakeResponse(archive)),
            ):
                with self.assertRaisesRegex(ArtifactError, "symlinked state"):
                    install_component(root, "beads", system="Linux", machine="x86_64")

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
