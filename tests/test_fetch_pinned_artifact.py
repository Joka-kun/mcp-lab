from __future__ import annotations

import hashlib
import io
import stat
import sys
import tarfile
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fetch_pinned_artifact as fetcher

URL = "https://github.com/example/releases/download/v1/tool.zip"


class Response(io.BytesIO):
    def __init__(self, content: bytes, final_url: str = URL):
        super().__init__(content)
        self.final_url = final_url

    def geturl(self) -> str:
        return self.final_url


def zip_archive(entries: list[tuple[str, bytes]]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return output.getvalue()


def tar_archive(name: str, content: bytes, *, symlink: bool = False) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        info = tarfile.TarInfo(name)
        if symlink:
            info.type = tarfile.SYMTYPE
            info.linkname = "outside"
            archive.addfile(info)
        else:
            info.size = len(content)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(content))
    return output.getvalue()


class PinnedArtifactFetcherTests(unittest.TestCase):
    def fetch(self, data: bytes, archive_format: str, member: str, output: Path, *, digest: str | None = None):
        expected = digest or hashlib.sha256(data).hexdigest()
        with patch.object(fetcher.urllib.request, "urlopen", return_value=Response(data)):
            fetcher.fetch_artifact(URL, expected, archive_format, member, output)

    def test_zip_download_is_hash_verified_and_writes_only_executable_member(self):
        payload = b"tunnel binary"
        archive = zip_archive([("release/tunnel-client", payload), ("release/README", b"ignored")])
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "bin" / "tunnel-client"
            self.fetch(archive, "zip", "tunnel-client", output)
            self.assertEqual(output.read_bytes(), payload)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o755)

    def test_tar_download_reads_regular_file_without_extracting_archive(self):
        payload = b"gitleaks binary"
        archive = tar_archive("gitleaks", payload)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "gitleaks"
            self.fetch(archive, "tar.gz", "gitleaks", output)
            self.assertEqual(output.read_bytes(), payload)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o755)

    def test_checksum_mismatch_preserves_existing_output(self):
        archive = zip_archive([("tunnel-client", b"untrusted")])
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "tunnel-client"
            output.write_bytes(b"existing")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                self.fetch(archive, "zip", "tunnel-client", output, digest="0" * 64)
            self.assertEqual(output.read_bytes(), b"existing")

    def test_plain_http_is_rejected_before_network_access(self):
        with patch.object(fetcher.urllib.request, "urlopen") as open_url:
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                fetcher.fetch_artifact("http://example.test/tool.zip", "0" * 64, "zip", "tool", Path("tool"))
            open_url.assert_not_called()

    def test_https_redirect_cannot_downgrade_to_http(self):
        archive = zip_archive([("tunnel-client", b"binary")])
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "tunnel-client"
            with patch.object(
                fetcher.urllib.request, "urlopen",
                return_value=Response(archive, "http://example.test/redirect"),
            ):
                with self.assertRaisesRegex(ValueError, "redirect must remain on HTTPS"):
                    fetcher.fetch_artifact(URL, hashlib.sha256(archive).hexdigest(), "zip", "tunnel-client", output)
            self.assertFalse(output.exists())

    def test_transient_network_failure_retries_then_succeeds(self):
        archive = zip_archive([("tunnel-client", b"binary")])
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "tunnel-client"
            with patch.object(
                fetcher.urllib.request, "urlopen",
                side_effect=[urllib.error.URLError("temporary"), Response(archive)],
            ) as open_url, patch.object(fetcher.time, "sleep") as sleep:
                fetcher.fetch_artifact(URL, hashlib.sha256(archive).hexdigest(), "zip", "tunnel-client", output)
            self.assertEqual(open_url.call_count, 2)
            sleep.assert_called_once_with(1)
            self.assertEqual(output.read_bytes(), b"binary")

    def test_duplicate_zip_member_is_rejected(self):
        archive = zip_archive([("one/tunnel-client", b"one"), ("two/tunnel-client", b"two")])
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "tunnel-client"
            with self.assertRaisesRegex(ValueError, "exactly one"):
                self.fetch(archive, "zip", "tunnel-client", output)
            self.assertFalse(output.exists())

    def test_zip_path_traversal_member_is_rejected(self):
        archive = zip_archive([("../tunnel-client", b"binary")])
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "tunnel-client"
            with self.assertRaisesRegex(ValueError, "safe match"):
                self.fetch(archive, "zip", "tunnel-client", output)
            self.assertFalse(output.exists())

    def test_zip_symlink_member_is_rejected(self):
        buffer = io.BytesIO()
        info = zipfile.ZipInfo("release/tunnel-client")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(info, "outside")
        data = buffer.getvalue()
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "tunnel-client"
            with self.assertRaisesRegex(ValueError, "regular file"):
                self.fetch(data, "zip", "tunnel-client", output)
            self.assertFalse(output.exists())

    def test_tar_symlink_member_is_rejected(self):
        archive = tar_archive("gitleaks", b"", symlink=True)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "gitleaks"
            with self.assertRaisesRegex(ValueError, "regular file"):
                self.fetch(archive, "tar.gz", "gitleaks", output)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
