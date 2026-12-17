"""Regression tests for the real Developer Component integrity model.

These reproduce the defect where ``developer_components`` reported
``integrity_verified=false`` for every component (it skipped digest checks) and
``lab_status.component_integrity_status`` stayed ``not_checked``, then pin the
correct behaviour: binaries are verified by SHA-256, Superpowers by Git blob
SHA of every pinned skill, and the aggregate status reflects real results.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import artifacts as artifact_module
from mcp_lab.artifacts import (
    component_integrity,
    developer_components_integrity,
    install_component,
)
from mcp_lab.components import load_manifest

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "versions" / "components.lock.json"
RELEASE_URL = "https://github.com/gastownhall/beads/releases/download/v1.3.4/beads_1.3.4_linux_amd64.tar.gz"


class FakeResponse(io.BytesIO):
    def __init__(self, content: bytes, url: str = RELEASE_URL):
        super().__init__(content)
        self.url = url

    def geturl(self) -> str:
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, traceback, tb):
        self.close()


def make_archive(member_name: str = "beads/bd", content: bytes = b"#!/bin/sh\necho bd 1.3.4\n") -> bytes:
    buffer = io.BytesIO()
    info = tarfile.TarInfo(member_name)
    info.size = len(content)
    info.mode = 0o755
    # The manifest and the mock download must agree across clock ticks.
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def beads_manifest(archive: bytes) -> dict:
    manifest = load_manifest(MANIFEST_PATH)
    beads = next(item for item in manifest["components"] if item["id"] == "beads")
    artifact = beads["artifacts"]["linux/amd64"]
    artifact["name"] = "beads_1.3.4_linux_amd64.tar.gz"
    artifact["size_bytes"] = len(archive)
    artifact["sha256"] = hashlib.sha256(archive).hexdigest()
    artifact["url"] = RELEASE_URL
    return manifest


class ArchiveFixtureTests(unittest.TestCase):
    def test_archive_fixture_is_independent_of_wall_clock(self):
        with patch("time.time", return_value=1000):
            first = make_archive()
        with patch("time.time", return_value=2000):
            second = make_archive()
        self.assertEqual(first, second)


class _IsolatedStateTestCase(unittest.TestCase):
    """Base case with a private owner-only state dir and cleared digest caches."""

    def setUp(self):
        artifact_module._clear_binary_digest_cache()
        artifact_module._clear_skill_blob_cache()
        self.addCleanup(artifact_module._clear_binary_digest_cache)
        self.addCleanup(artifact_module._clear_skill_blob_cache)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.root / "state")})
        environment.start()
        self.addCleanup(environment.stop)

    def install_beads(self, manifest):
        with (
            patch("mcp_lab.artifacts.load_manifest", return_value=manifest),
            patch("urllib.request.urlopen", side_effect=lambda *args, **kwargs: FakeResponse(make_archive())),
        ):
            return install_component(self.root, "beads", manifest_path=MANIFEST_PATH,
                                     system="Linux", machine="x86_64")


class BinaryIntegrityTests(_IsolatedStateTestCase):
    def setUp(self):
        super().setUp()
        self.archive = make_archive()
        self.manifest = beads_manifest(self.archive)
        self.binary = self.install_beads(self.manifest)
        self.receipt_path = self.binary.parent.parent / "install.json"

    def _integrity(self):
        with patch("mcp_lab.artifacts.load_manifest", return_value=self.manifest):
            return component_integrity(self.root, "beads", manifest_path=MANIFEST_PATH,
                                       system="Linux", machine="x86_64")

    def test_correct_binary_is_verified(self):
        self.assertEqual(self._integrity()["state"], "verified")

    def test_single_byte_change_is_mismatch(self):
        data = bytearray(self.binary.read_bytes())
        data[0] = (data[0] + 1) % 256  # same size, different content
        self.binary.write_bytes(bytes(data))
        self.assertEqual(self._integrity()["state"], "mismatch")

    def test_missing_binary_is_unavailable(self):
        self.binary.unlink()
        self.assertEqual(self._integrity()["state"], "unavailable")

    def test_version_mismatch_is_mismatch(self):
        receipt = json.loads(self.receipt_path.read_text())
        receipt["version"] = "9.9.9"
        self.receipt_path.write_text(json.dumps(receipt))
        self.assertEqual(self._integrity()["state"], "mismatch")

    def test_wrong_architecture_is_mismatch(self):
        receipt = json.loads(self.receipt_path.read_text())
        receipt["platform"] = "linux/arm64"
        self.receipt_path.write_text(json.dumps(receipt))
        self.assertEqual(self._integrity()["state"], "mismatch")

    def test_recheck_after_change_does_not_use_stale_digest(self):
        self.assertEqual(self._integrity()["state"], "verified")
        data = bytearray(self.binary.read_bytes())
        data[-1] = (data[-1] + 1) % 256
        self.binary.write_bytes(bytes(data))
        self.assertEqual(self._integrity()["state"], "mismatch")


class SuperpowersIntegrityTests(_IsolatedStateTestCase):
    def _manifest_with_skills(self, skills):
        manifest = load_manifest(MANIFEST_PATH)
        next(item for item in manifest["components"] if item["id"] == "superpowers")["skills"] = skills
        return manifest

    def _integrity(self, manifest):
        with patch("mcp_lab.artifacts.load_manifest", return_value=manifest):
            return component_integrity(self.root, "superpowers", manifest_path=MANIFEST_PATH)

    def test_real_vendored_skills_are_verified(self):
        result = self._integrity(load_manifest(MANIFEST_PATH))
        self.assertEqual(result["state"], "verified")
        self.assertEqual(result["skills"], 15)
        self.assertEqual(result["commit"], "22f0b463e7a5e579904dd6211a520321035526f7")

    def test_missing_binary_is_not_an_error(self):
        # Superpowers has no executable; a verified blob set is the integrity proof.
        self.assertEqual(self._integrity(load_manifest(MANIFEST_PATH))["state"], "verified")

    def test_changed_skill_is_mismatch(self):
        good = self.root / "SKILL.md"
        good.write_text("# brainstorming\n")
        blob = artifact_module._git_blob_sha(good.read_bytes())
        skills = [{"id": "brainstorming", "path": str(good), "blob_sha": blob}]
        self.assertEqual(self._integrity(self._manifest_with_skills(skills))["state"], "verified")
        good.write_text("# brainstorming changed\n")
        artifact_module._clear_skill_blob_cache()
        self.assertEqual(self._integrity(self._manifest_with_skills(skills))["state"], "mismatch")

    def test_missing_skill_is_unavailable(self):
        skills = [{"id": "ghost", "path": str(self.root / "absent" / "SKILL.md"), "blob_sha": "0" * 40}]
        self.assertEqual(self._integrity(self._manifest_with_skills(skills))["state"], "unavailable")


class AggregateIntegrityTests(_IsolatedStateTestCase):
    def _aggregate(self, manifest):
        with patch("mcp_lab.artifacts.load_manifest", return_value=manifest):
            return developer_components_integrity(self.root, manifest_path=MANIFEST_PATH,
                                                  system="Linux", machine="x86_64")

    def test_aggregate_loads_manifest_once_and_rechecks_same_size_tampering(self):
        manifest = beads_manifest(make_archive())
        binary = self.install_beads(manifest)
        with patch("mcp_lab.artifacts.load_manifest", return_value=manifest) as load:
            first = developer_components_integrity(
                self.root, manifest_path=MANIFEST_PATH, system="Linux", machine="x86_64",
            )
            self.assertEqual(load.call_count, 1)
            self.assertEqual(first["components"]["beads"]["state"], "verified")

            data = bytearray(binary.read_bytes())
            data[0] = (data[0] + 1) % 256
            binary.write_bytes(data)
            second = developer_components_integrity(
                self.root, manifest_path=MANIFEST_PATH, system="Linux", machine="x86_64",
            )
            self.assertEqual(load.call_count, 2)
            self.assertEqual(second["components"]["beads"]["state"], "mismatch")
            self.assertEqual(first["components"]["beads"]["state"], "verified")

    def test_combined_snapshot_reuses_reads_and_rechecks_next_request(self):
        manifest = beads_manifest(make_archive())
        binary = self.install_beads(manifest)
        with (
            patch("mcp_lab.artifacts.load_manifest", return_value=manifest) as load,
            patch("mcp_lab.artifacts._active_version", wraps=artifact_module._active_version) as active,
            patch("mcp_lab.artifacts._find_installed", wraps=artifact_module._find_installed) as find,
        ):
            inventory, integrity = artifact_module.component_snapshot(self.root, system="Linux", machine="x86_64")
            self.assertEqual(load.call_count, 1)
            self.assertEqual(active.call_count, 3)
            self.assertEqual(integrity["components"]["beads"]["state"], "verified")
            self.assertTrue(next(x for x in inventory if x["id"] == "beads")["installed"])
            bead_lookups = [c for c in find.call_args_list if c.args[1] == "beads" and c.args[0] is not None]
            self.assertEqual(len(bead_lookups), 1)
            data = bytearray(binary.read_bytes()); data[0] ^= 1
            binary.write_bytes(data)
            _, again = artifact_module.component_snapshot(self.root, system="Linux", machine="x86_64")
            self.assertEqual(again["components"]["beads"]["state"], "mismatch")

    def test_combined_snapshot_retains_mismatch_despite_inventory_fallback(self):
        manifest = beads_manifest(make_archive())
        binary = self.install_beads(manifest)
        bundled = self.root / "bundled"
        target = bundled / "beads" / "1.3.4" / "linux_amd64"
        target.parent.mkdir(parents=True)
        shutil.copytree(binary.parent.parent, target)
        (target / "install.json").write_text("{}")
        with patch("mcp_lab.artifacts.load_manifest", return_value=manifest), patch.dict(
            os.environ, {"MCP_LAB_BUNDLED_COMPONENTS_DIR": str(bundled)},
        ):
            inventory, integrity = artifact_module.component_snapshot(self.root, system="Linux", machine="x86_64")
        self.assertEqual(next(x for x in inventory if x["id"] == "beads")["binary"], str(binary))
        self.assertEqual(integrity["components"]["beads"]["state"], "mismatch")
        self.assertEqual(integrity["status"], "failed")

    def test_partial_when_some_components_unavailable(self):
        manifest = beads_manifest(make_archive())
        self.install_beads(manifest)
        result = self._aggregate(manifest)
        self.assertEqual(result["components"]["beads"]["state"], "verified")
        self.assertEqual(result["components"]["superpowers"]["state"], "verified")
        self.assertEqual(result["components"]["openspec"]["state"], "unavailable")
        self.assertEqual(result["status"], "partial")

    def test_mismatch_aggregates_failed(self):
        manifest = beads_manifest(make_archive())
        binary = self.install_beads(manifest)
        data = bytearray(binary.read_bytes())
        data[0] = (data[0] + 1) % 256
        binary.write_bytes(bytes(data))
        result = self._aggregate(manifest)
        self.assertEqual(result["components"]["beads"]["state"], "mismatch")
        self.assertEqual(result["status"], "failed")

    def test_qualification_does_not_replace_integrity(self):
        # beads is qualified in the manifest, but a tampered binary is still mismatch.
        manifest = beads_manifest(make_archive())
        beads = next(item for item in manifest["components"] if item["id"] == "beads")
        self.assertEqual(beads["verification"]["status"], "qualified")
        binary = self.install_beads(manifest)
        data = bytearray(binary.read_bytes())
        data[0] = (data[0] + 1) % 256
        binary.write_bytes(bytes(data))
        with patch("mcp_lab.artifacts.load_manifest", return_value=manifest):
            result = component_integrity(self.root, "beads", manifest_path=MANIFEST_PATH,
                                         system="Linux", machine="x86_64")
        self.assertEqual(result["state"], "mismatch")


if __name__ == "__main__":
    unittest.main()