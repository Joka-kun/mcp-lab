from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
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

from mcp_lab import artifacts as artifact_module
from mcp_lab import components as component_module
from mcp_lab.artifacts import (
    ArtifactError,
    activate_component,
    component_install_evidence,
    component_install_status,
    component_inventory,
    component_health,
    install_component,
    rollback_component,
    _existing_directory_chain,
    linux_architecture,
)
from mcp_lab.components import load_manifest
from tests import HermeticStateMixin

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


class ArtifactInstallerTests(HermeticStateMixin, unittest.TestCase):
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

    def test_explicit_project_roots_keep_component_installs_separate(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            first_root = Path(temporary) / "first"
            second_root = Path(temporary) / "second"
            first_root.mkdir()
            second_root.mkdir()
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", side_effect=lambda *args, **kwargs: FakeResponse(archive)) as opener,
            ):
                first = install_component(first_root, "beads", system="Linux", machine="x86_64")
                second = install_component(second_root, "beads", system="Linux", machine="x86_64")
            self.assertTrue(first.is_relative_to(first_root / ".state/components"))
            self.assertTrue(second.is_relative_to(second_root / ".state/components"))
            self.assertNotEqual(first, second)
            self.assertEqual(opener.call_count, 2)

    def test_legacy_component_install_is_reused_and_project_copy_wins(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            source_project = root / "legacy-source"
            legacy_state = root / "legacy-state"
            project.mkdir()
            source_project.mkdir()
            legacy_state.mkdir()
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", side_effect=lambda *args, **kwargs: FakeResponse(archive)),
            ):
                legacy_source_binary = install_component(
                    source_project, "beads", system="Linux", machine="x86_64",
                )
                shutil.copytree(source_project / ".state/components", legacy_state / "components")
                canonical_binary = install_component(
                    project, "beads", system="Linux", machine="x86_64",
                )
            legacy_contents = (legacy_state / "components/beads/1.3.4/linux_amd64/bin/bd").read_bytes()
            with (
                patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(legacy_state)}),
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen") as opener,
            ):
                self.assertEqual(
                    install_component(project, "beads", system="Linux", machine="x86_64"),
                    canonical_binary,
                )
                shutil.rmtree(project / ".state/components")
                self.assertEqual(
                    install_component(project, "beads", system="Linux", machine="x86_64"),
                    legacy_state / "components/beads/1.3.4/linux_amd64/bin/bd",
                )
                self.assertEqual(
                    component_install_status(project, "beads", system="Linux", machine="x86_64"),
                    legacy_state / "components/beads/1.3.4/linux_amd64/bin/bd",
                )
            opener.assert_not_called()
            self.assertEqual(legacy_source_binary.read_bytes(), legacy_contents)
            self.assertEqual(
                (legacy_state / "components/beads/1.3.4/linux_amd64/bin/bd").read_bytes(),
                legacy_contents,
            )

    def test_truncated_download_retries_then_verifies(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch(
                    "urllib.request.urlopen",
                    side_effect=[FakeResponse(archive[: len(archive) // 2]), FakeResponse(archive)],
                ) as opener,
            ):
                binary = install_component(root, "beads", system="Linux", machine="x86_64")
                self.assertEqual(binary.read_bytes(), b"#!/bin/sh\necho bd 1.3.4\n")
                self.assertEqual(opener.call_count, 2)

    def test_repeatedly_truncated_download_fails_closed_after_bounded_attempts(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            truncated = FakeResponse(archive[: len(archive) // 2])
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch(
                    "urllib.request.urlopen",
                    side_effect=[truncated, truncated, truncated],
                ) as opener,
            ):
                with self.assertRaisesRegex(ArtifactError, "after 3 attempts"):
                    install_component(root, "beads", system="Linux", machine="x86_64")
                self.assertEqual(opener.call_count, 3)

    def test_catalogued_rollback_version_can_be_staged_but_unknown_version_is_refused(self):
        archive = make_archive(content=b"#!/bin/sh\necho bd 1.3.3\n")
        manifest = load_manifest(ROOT / "versions" / "components.lock.json")
        beads = next(item for item in manifest["components"] if item["id"] == "beads")
        pinned = beads["version_catalog"]["1.3.3"]["linux/amd64"]
        pinned.update({
            "size_bytes": len(archive),
            "sha256": hashlib.sha256(archive).hexdigest(),
            "url": "https://github.com/gastownhall/beads/releases/download/v1.3.3/beads_1.3.3_linux_amd64.tar.gz",
        })
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)) as opener,
            ):
                binary = install_component(root, "beads", version="1.3.3", system="Linux", machine="x86_64")
                evidence = component_install_evidence(
                    root, "beads", version="1.3.3", system="Linux", machine="x86_64"
                )
                self.assertEqual(binary.read_bytes(), b"#!/bin/sh\necho bd 1.3.3\n")
                self.assertEqual(evidence.version, "1.3.3")
                self.assertTrue(binary.is_relative_to(root / ".state/components/beads/1.3.3"))
                with self.assertRaisesRegex(ArtifactError, "no trusted artifact"):
                    install_component(root, "beads", version="1.3.2", system="Linux", machine="x86_64")
                self.assertEqual(opener.call_count, 1)

    def test_confirmed_activation_and_rollback_follow_catalog_and_health(self):
        current_archive = make_archive(content=b"#!/bin/sh\necho bd 1.3.4\n")
        previous_archive = make_archive(content=b"#!/bin/sh\necho bd 1.3.3\n")
        manifest = load_manifest(ROOT / "versions" / "components.lock.json")
        beads = next(item for item in manifest["components"] if item["id"] == "beads")
        beads["artifacts"]["linux/amd64"].update({
            "size_bytes": len(current_archive),
            "sha256": hashlib.sha256(current_archive).hexdigest(),
        })
        beads["version_catalog"]["1.3.4"] = beads["artifacts"]
        beads["version_catalog"]["1.3.3"]["linux/amd64"].update({
            "size_bytes": len(previous_archive),
            "sha256": hashlib.sha256(previous_archive).hexdigest(),
        })
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "mcp-lab"
            root.mkdir()
            state = Path(temporary) / "state"
            with (
                patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}),
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", side_effect=[FakeResponse(current_archive), FakeResponse(previous_archive)]),
                patch("mcp_lab.artifacts.component_health", side_effect=lambda _root, cid, **kw: {
                    "component": cid, "expected_version": kw["version"], "status": "healthy"
                }),
            ):
                with self.assertRaisesRegex(ArtifactError, "explicit confirmation"):
                    activate_component(root, "beads", "1.3.4")
                install_component(root, "beads", system="Linux", machine="x86_64")
                install_component(root, "beads", version="1.3.3", system="Linux", machine="x86_64")
                activate_component(root, "beads", "1.3.4", confirm=True, system="Linux", machine="x86_64")
                with patch("mcp_lab.artifacts.component_health", return_value={
                    "component": "beads", "expected_version": "1.3.3", "status": "unhealthy", "reason": "timeout"
                }):
                    with self.assertRaisesRegex(ArtifactError, "health probe failed"):
                        activate_component(root, "beads", "1.3.3", confirm=True, system="Linux", machine="x86_64")
                self.assertEqual(
                    component_install_evidence(root, "beads", system="Linux", machine="x86_64").version,
                    "1.3.4",
                )
                activate_component(root, "beads", "1.3.3", confirm=True, system="Linux", machine="x86_64")
                self.assertEqual(
                    component_install_evidence(root, "beads", system="Linux", machine="x86_64").version,
                    "1.3.3",
                )
                beads_row = next(
                    row for row in component_inventory(root, system="Linux", machine="x86_64")
                    if row["id"] == "beads"
                )
                self.assertEqual(beads_row["version"], "1.3.3")
                self.assertTrue(beads_row["installed"])
                rollback_component(root, "beads", confirm=True, system="Linux", machine="x86_64")
                self.assertEqual(
                    component_install_evidence(root, "beads", system="Linux", machine="x86_64").version,
                    "1.3.4",
                )

    def test_health_probe_defaults_to_sqlite_active_version(self):
        archive = make_archive(content=b"#!/bin/sh\necho bd 1.3.3\n")
        manifest = load_manifest(ROOT / "versions" / "components.lock.json")
        beads = next(item for item in manifest["components"] if item["id"] == "beads")
        artifact = beads["version_catalog"]["1.3.3"]["linux/amd64"]
        artifact.update({"size_bytes": len(archive), "sha256": hashlib.sha256(archive).hexdigest()})
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "mcp-lab"
            root.mkdir()
            state = Path(temporary) / "state"
            with (
                patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}),
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                install_component(root, "beads", version="1.3.3", system="Linux", machine="x86_64")
                from mcp_lab.state import activate_component_version

                activate_component_version(root, "beads", "1.3.3", artifact["sha256"])
                result = component_health(root, "beads", system="Linux", machine="x86_64")
        self.assertEqual(result, {"component": "beads", "expected_version": "1.3.3", "status": "healthy"})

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

    def test_integrity_digest_cache_reuses_only_unchanged_binary_identity(self):
        archive = make_archive()
        manifest = beads_manifest(archive)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("urllib.request.urlopen", return_value=FakeResponse(archive)),
            ):
                binary = install_component(root, "beads", system="Linux", machine="x86_64")

            artifact_module._clear_binary_digest_cache()
            self.addCleanup(artifact_module._clear_binary_digest_cache)
            original_hash = artifact_module._sha256_fd
            with (
                patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
                patch("mcp_lab.artifacts._sha256_fd", wraps=original_hash) as hasher,
            ):
                self.assertEqual(
                    component_install_status(root, "beads", system="Linux", machine="x86_64"),
                    binary,
                )
                self.assertEqual(
                    component_install_status(root, "beads", system="Linux", machine="x86_64"),
                    binary,
                )
                self.assertEqual(hasher.call_count, 1)

                original = binary.stat()
                binary.write_bytes(b"X" * original.st_size)
                os.utime(binary, ns=(original.st_atime_ns, original.st_mtime_ns))
                with self.assertRaisesRegex(ArtifactError, "binary SHA-256 mismatch"):
                    component_install_status(root, "beads", system="Linux", machine="x86_64")
                self.assertEqual(hasher.call_count, 2)

    def test_skill_digest_rejects_replaced_path_on_cold_and_warm_cache(self):
        original_read = artifact_module._read_fd_all
        original_identity = artifact_module._binary_stat_identity
        self.addCleanup(artifact_module._clear_skill_blob_cache)
        for warm in (False, True):
            with self.subTest(warm=warm), tempfile.TemporaryDirectory() as temporary:
                artifact_module._clear_skill_blob_cache()
                skill = Path(temporary) / 'skill.md'
                replacement = Path(temporary) / 'replacement.md'
                skill.write_bytes(b'old')
                replacement.write_bytes(b'new')
                if warm:
                    artifact_module._verified_skill_blob_sha(skill)
                def read_and_replace(fd):
                    data = original_read(fd)
                    os.replace(replacement, skill)
                    return data
                def identity_and_replace(info):
                    result = original_identity(info)
                    if replacement.exists():
                        os.replace(replacement, skill)
                    return result
                target = '_binary_stat_identity' if warm else '_read_fd_all'
                effect = identity_and_replace if warm else read_and_replace
                with patch.object(artifact_module, target, side_effect=effect):
                    with self.assertRaisesRegex(ArtifactError, "changed during integrity verification"):
                        artifact_module._verified_skill_blob_sha(skill)
                self.assertEqual(len(artifact_module._SKILL_BLOB_CACHE), int(warm))
                self.assertEqual(artifact_module._verified_skill_blob_sha(skill),
                                 artifact_module._git_blob_sha(b'new'))

    def test_skill_digest_reuses_unchanged_file(self):
        self.addCleanup(artifact_module._clear_skill_blob_cache)
        artifact_module._clear_skill_blob_cache()
        with tempfile.TemporaryDirectory() as temporary:
            skill = Path(temporary) / 'skill.md'
            skill.write_bytes(b'content')
            with patch.object(artifact_module, '_read_fd_all', wraps=artifact_module._read_fd_all) as read:
                first = artifact_module._verified_skill_blob_sha(skill)
                self.assertEqual(artifact_module._verified_skill_blob_sha(skill), first)
                self.assertEqual(read.call_count, 1)

    @unittest.skipUnless(hasattr(os, 'mkfifo') and getattr(os, 'O_NONBLOCK', 0), 'FIFO requires POSIX')
    def test_skill_digest_rejects_fifo_without_blocking(self):
        with tempfile.TemporaryDirectory() as temporary:
            skill = Path(temporary) / 'skill.md'
            os.mkfifo(skill)
            with self.assertRaisesRegex(ArtifactError, "not a regular file"):
                artifact_module._verified_skill_blob_sha(skill)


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
                patch(
                    "urllib.request.urlopen",
                    side_effect=[FakeResponse(archive) for _ in range(3)],
                ),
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
