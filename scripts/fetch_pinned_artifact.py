from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

CHUNK_SIZE = 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")


def _validate_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("artifact URL must be an absolute HTTPS URL without embedded credentials")


def _download(url: str, archive: Path, expected_sha256: str) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "mcp-lab-build/1"})
    for attempt in range(3):
        digest = hashlib.sha256()
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                final_url = urllib.parse.urlsplit(response.geturl())
                if final_url.scheme != "https" or not final_url.hostname:
                    raise ValueError("artifact redirect must remain on HTTPS")
                with archive.open("wb") as output:
                    while chunk := response.read(CHUNK_SIZE):
                        digest.update(chunk)
                        output.write(chunk)
            if digest.hexdigest() != expected_sha256:
                raise ValueError("artifact archive SHA-256 mismatch")
            return
        except (OSError, TimeoutError, urllib.error.URLError) as exc:
            archive.unlink(missing_ok=True)
            if attempt == 2:
                raise RuntimeError("artifact download failed after three attempts") from exc
            time.sleep(2 ** attempt)


def _validate_member_path(name: str, member: str) -> None:
    path = PurePosixPath(name)
    if path.name != member or path.is_absolute() or ".." in path.parts:
        raise ValueError("archive member path is not a safe match")


def _write_executable(source, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{output.name}.", dir=output.parent)
    try:
        with os.fdopen(descriptor, "wb") as target:
            shutil.copyfileobj(source, target, CHUNK_SIZE)
        os.chmod(temporary_name, 0o755)
        os.replace(temporary_name, output)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def _copy_zip_member(archive: Path, member: str, output: Path) -> None:
    with zipfile.ZipFile(archive) as source:
        matches = []
        for info in source.infolist():
            if info.is_dir() or PurePosixPath(info.filename).name != member:
                continue
            _validate_member_path(info.filename, member)
            mode = (info.external_attr >> 16) & 0xFFFF
            file_type = stat.S_IFMT(mode)
            if file_type not in (0, stat.S_IFREG):
                raise ValueError("ZIP target member is not a regular file")
            matches.append(info)
        if len(matches) != 1:
            raise ValueError("ZIP archive must contain exactly one matching regular file")
        with source.open(matches[0]) as content:
            _write_executable(content, output)


def _copy_tar_member(archive: Path, member: str, output: Path) -> None:
    with tarfile.open(archive, "r:gz") as source:
        matches = [
            info for info in source.getmembers()
            if PurePosixPath(info.name).name == member
        ]
        if len(matches) != 1:
            raise ValueError("TAR archive must contain exactly one matching member")
        info = matches[0]
        _validate_member_path(info.name, member)
        if not info.isfile():
            raise ValueError("TAR target member is not a regular file")
        content = source.extractfile(info)
        if content is None:
            raise ValueError("TAR target member has no readable content")
        with content:
            _write_executable(content, output)


def fetch_artifact(
    url: str,
    expected_sha256: str,
    archive_format: str,
    member: str,
    output: Path | str,
) -> None:
    _validate_url(url)
    if not SHA256.fullmatch(expected_sha256):
        raise ValueError("expected SHA-256 must be 64 lowercase hexadecimal characters")
    if archive_format not in {"zip", "tar.gz"}:
        raise ValueError("archive format must be zip or tar.gz")
    if member in {"", ".", ".."} or PurePosixPath(member).name != member:
        raise ValueError("member must be a plain filename")

    output_path = Path(output)
    with tempfile.TemporaryDirectory(prefix="mcp-lab-artifact-") as temporary:
        archive = Path(temporary) / "artifact.archive"
        _download(url, archive, expected_sha256)
        if archive_format == "zip":
            _copy_zip_member(archive, member, output_path)
        else:
            _copy_tar_member(archive, member, output_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch one checksum-pinned executable from an HTTPS archive.")
    parser.add_argument("--url", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--archive-format", choices=("zip", "tar.gz"), required=True)
    parser.add_argument("--member", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        fetch_artifact(args.url, args.sha256, args.archive_format, args.member, args.output)
    except (OSError, RuntimeError, ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
        print(f"fetch-pinned-artifact: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
