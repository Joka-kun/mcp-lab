"""Install checksum-pinned upstream binaries into project-local state.

Only verified release archives are read. Archive paths are never extracted:
the installer copies one explicitly allowlisted regular-file member into a
versioned project-local directory and writes an installation receipt.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import platform
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp_lab.components import load_manifest

_ARCHITECTURES = {
    "x86_64": "linux/amd64",
    "amd64": "linux/amd64",
    "aarch64": "linux/arm64",
    "arm64": "linux/arm64",
}
_EXECUTABLES = {
    "beads": ("bd",),
    "openspec": ("openspec", "openspec-linux-x64", "openspec-linux-arm64"),
    "codebase-memory": ("codebase-memory-mcp",),
}
_CANONICAL_EXECUTABLE = {
    "beads": "bd",
    "openspec": "openspec",
    "codebase-memory": "codebase-memory-mcp",
}
_ALLOWED_REDIRECT_HOSTS = {
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_SEGMENT = re.compile(r"^[a-z0-9][a-z0-9.+_-]{0,63}$")
_MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
_MAX_BINARY_BYTES = 512 * 1024 * 1024
_MAX_RECEIPT_BYTES = 64 * 1024
_IO_CHUNK_BYTES = 1024 * 1024


class ArtifactError(RuntimeError):
    """A pinned artifact could not be installed safely."""


@dataclass(frozen=True, slots=True)
class ComponentInstallEvidence:
    """Validated executable identity and integrity digests for one component."""

    binary: Path
    version: str
    artifact_sha256: str
    binary_sha256: str


def linux_architecture(system: str | None = None, machine: str | None = None) -> str:
    """Return the manifest key for a supported Linux host architecture."""
    selected_system = system or platform.system()
    selected_machine = (machine or platform.machine()).lower()
    if selected_system.lower() != "linux" or selected_machine not in _ARCHITECTURES:
        raise ArtifactError(
            f"unsupported host platform: {selected_system}/{selected_machine}; "
            "supported targets are linux/amd64 and linux/arm64"
        )
    return _ARCHITECTURES[selected_machine]


def _safe_segment(value: str) -> None:
    if not isinstance(value, str) or not _SAFE_SEGMENT.fullmatch(value):
        raise ArtifactError("component identity or version is not a safe path segment")


def _safe_directory_chain(root: Path, parts: tuple[str, ...]) -> Path:
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ArtifactError(f"refusing symlinked state directory: {current}")
        try:
            current.mkdir(mode=0o700)
        except FileExistsError:
            pass
        if current.is_symlink() or not current.is_dir():
            raise ArtifactError(f"state path is not a real directory: {current}")
        current.chmod(0o700)
    return current


def _existing_directory_chain(root: Path, parts: tuple[str, ...]) -> Path | None:
    """Inspect each existing state directory with one no-follow metadata lookup."""
    current = root
    for part in parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ArtifactError(f"cannot inspect state directory: {current}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise ArtifactError(f"refusing symlinked state directory: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise ArtifactError(f"state path is not a real directory: {current}")
    return current


def _project_root(value: Path) -> Path:
    root = value.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ArtifactError(f"project root is not a directory: {root}")
    return root


def _component(manifest: dict[str, Any], component_id: str) -> dict[str, Any]:
    if component_id == "superpowers":
        raise ArtifactError("Superpowers is agent-side; install it through the selected agent harness")
    for item in manifest["components"]:
        if item["id"] == component_id:
            return item
    raise ArtifactError(f"unsupported Developer Ecosystem component: {component_id}")


def _artifact_for(component: dict[str, Any], architecture: str) -> dict[str, Any]:
    artifacts = component.get("artifacts")
    artifact = artifacts.get(architecture) if isinstance(artifacts, dict) else None
    if not isinstance(artifact, dict):
        raise ArtifactError(f"{component['id']} has no pinned artifact for {architecture}")
    if type(artifact.get("size_bytes")) is not int or artifact["size_bytes"] <= 0:
        raise ArtifactError(f"{component['id']} artifact has an invalid pinned size")
    if not isinstance(artifact.get("sha256"), str) or not _SHA256.fullmatch(artifact["sha256"]):
        raise ArtifactError(f"{component['id']} artifact has an invalid SHA-256 pin")
    if not isinstance(artifact.get("url"), str):
        raise ArtifactError(f"{component['id']} artifact URL is missing")
    if not isinstance(artifact.get("name"), str) or not artifact["name"].endswith(".tar.gz"):
        raise ArtifactError(f"{component['id']} must use a pinned .tar.gz release archive")
    return artifact


def _validate_release_url(url: str) -> None:
    from urllib.parse import urlsplit

    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or "/releases/download/" not in parsed.path
        or parsed.username
        or parsed.password
    ):
        raise ArtifactError("artifact URL must be an official HTTPS GitHub release asset URL")


def _download_verified(
    url: str,
    expected_size: int,
    expected_sha256: str,
    destination: Path,
) -> None:
    from urllib.parse import urlsplit
    from urllib.request import Request, urlopen

    _validate_release_url(url)
    if expected_size > _MAX_ARCHIVE_BYTES:
        raise ArtifactError("pinned archive exceeds the installer size limit")
    request = Request(
        url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": "MCP-Lab-artifact-installer/0.1",
        },
    )
    digest = hashlib.sha256()
    received = 0
    try:
        with urlopen(request, timeout=60) as response:
            final_host = urlsplit(response.geturl()).hostname
            if final_host not in _ALLOWED_REDIRECT_HOSTS:
                raise ArtifactError(f"release redirected to an untrusted host: {final_host}")
            with destination.open("xb") as output:
                while True:
                    chunk = response.read(_IO_CHUNK_BYTES)
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > expected_size or received > _MAX_ARCHIVE_BYTES:
                        raise ArtifactError("download exceeded the pinned archive size")
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
    except ArtifactError:
        raise
    except Exception as exc:
        raise ArtifactError(f"could not download pinned artifact: {type(exc).__name__}") from exc
    if received != expected_size:
        raise ArtifactError(
            f"artifact size mismatch: expected {expected_size}, received {received}"
        )
    if digest.hexdigest() != expected_sha256:
        raise ArtifactError("artifact SHA-256 does not match the pinned digest")


def _copy_bounded(source: Any, destination: Path, maximum: int, expected_size: int) -> None:
    copied = 0
    with destination.open("xb") as output:
        while True:
            chunk = source.read(_IO_CHUNK_BYTES)
            if not chunk:
                break
            copied += len(chunk)
            if copied > maximum or copied > expected_size:
                raise ArtifactError("extracted executable exceeded its declared size")
            output.write(chunk)
        output.flush()
        os.fsync(output.fileno())
    if copied != expected_size or copied == 0:
        raise ArtifactError("archive executable size did not match its header")


def _extract_executable(archive_path: Path, destination: Path, allowed_names: tuple[str, ...]) -> None:
    import tarfile
    from pathlib import PurePosixPath

    matches: list[Any] = []
    try:
        with tarfile.open(archive_path, mode="r:gz") as archive:
            for index, member in enumerate(archive):
                if index >= 10000:
                    raise ArtifactError("archive contains too many entries")
                name = member.name
                path = PurePosixPath(name)
                if "\\" in name or path.is_absolute() or ".." in path.parts:
                    if path.name in allowed_names:
                        raise ArtifactError("archive executable has an unsafe member path")
                    continue
                if path.name in allowed_names:
                    if not member.isfile() or member.size <= 0 or member.size > _MAX_BINARY_BYTES:
                        raise ArtifactError("archive executable is not a bounded regular file")
                    matches.append(member)
            if len(matches) != 1:
                raise ArtifactError(
                    f"archive must contain exactly one expected executable; found {len(matches)}"
                )
            source = archive.extractfile(matches[0])
            if source is None:
                raise ArtifactError("could not read executable from release archive")
            with source:
                _copy_bounded(source, destination, _MAX_BINARY_BYTES, matches[0].size)
    except ArtifactError:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise ArtifactError("release archive is not a valid gzip tar archive") from exc
    destination.chmod(0o755)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(_IO_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _open_directory_at(
    path: Path,
    *,
    name: str | None = None,
    dir_fd: int | None = None,
) -> int | None:
    """Open one real directory without following its final path component."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        if dir_fd is None:
            descriptor = os.open(path, flags)
        else:
            if name is None:
                raise ValueError("a relative directory name is required with dir_fd")
            descriptor = os.open(name, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            try:
                if dir_fd is None:
                    info = path.lstat()
                else:
                    if name is None:
                        return None
                    info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except OSError:
                return None
            if stat.S_ISLNK(info.st_mode):
                raise ArtifactError(
                    f"refusing symlink inside component installation: {path}"
                ) from exc
        return None
    try:
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            return descriptor
    except OSError:
        pass
    os.close(descriptor)
    return None


def _open_regular_file_at(
    name: str,
    path: Path,
    dir_fd: int,
    *,
    metadata_only: bool = False,
) -> tuple[int, os.stat_result] | None:
    """Open one regular file relative to a validated directory without following symlinks."""
    flags = os.O_NOFOLLOW | os.O_CLOEXEC
    if metadata_only and hasattr(os, "O_PATH"):
        flags |= os.O_PATH
    else:
        flags |= os.O_RDONLY | os.O_NONBLOCK
    try:
        descriptor = os.open(name, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            try:
                info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except OSError:
                return None
            if stat.S_ISLNK(info.st_mode):
                raise ArtifactError(
                    f"refusing symlink inside component installation: {path}"
                ) from exc
        return None
    try:
        info = os.fstat(descriptor)
    except OSError:
        os.close(descriptor)
        return None
    if stat.S_ISLNK(info.st_mode):
        os.close(descriptor)
        raise ArtifactError(f"refusing symlink inside component installation: {path}")
    if not stat.S_ISREG(info.st_mode):
        os.close(descriptor)
        return None
    return descriptor, info


def _read_fd_bounded(descriptor: int, limit: int) -> bytes:
    os.lseek(descriptor, 0, os.SEEK_SET)
    result = bytearray()
    while len(result) <= limit:
        chunk = os.read(descriptor, min(_IO_CHUNK_BYTES, limit + 1 - len(result)))
        if not chunk:
            break
        result.extend(chunk)
    return bytes(result)


def _sha256_fd(descriptor: int) -> str:
    """Hash the already-open regular file instead of reopening its pathname."""
    digest = hashlib.sha256()
    os.lseek(descriptor, 0, os.SEEK_SET)
    while chunk := os.read(descriptor, _IO_CHUNK_BYTES):
        digest.update(chunk)
    return digest.hexdigest()


def _installed_binary(
    target: Path,
    component_id: str,
    version: str,
    architecture: str,
    artifact: dict[str, Any],
    *,
    verify_integrity: bool = True,
) -> tuple[Path, dict[str, Any]] | None:
    target_fd = _open_directory_at(target)
    if target_fd is None:
        return None
    try:
        binary_dir = target / "bin"
        binary_dir_fd = _open_directory_at(binary_dir, name="bin", dir_fd=target_fd)
        if binary_dir_fd is None:
            return None
        try:
            receipt_path = target / "install.json"
            opened_receipt = _open_regular_file_at(
                "install.json", receipt_path, target_fd
            )
            if opened_receipt is None:
                return None
            receipt_fd, receipt_info = opened_receipt
            try:
                if receipt_info.st_size > _MAX_RECEIPT_BYTES:
                    return None
                try:
                    raw_receipt = _read_fd_bounded(receipt_fd, _MAX_RECEIPT_BYTES)
                except OSError:
                    return None
                if len(raw_receipt) > _MAX_RECEIPT_BYTES:
                    return None
                try:
                    data = json.loads(raw_receipt.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return None
            finally:
                os.close(receipt_fd)

            if not isinstance(data, dict):
                return None
            binary_name = _CANONICAL_EXECUTABLE[component_id]
            binary = binary_dir / binary_name
            expected = {
                "schema_version": 2,
                "component_id": component_id,
                "version": version,
                "platform": architecture,
                "artifact_sha256": artifact["sha256"],
                "binary_path": f"bin/{binary_name}",
            }
            if any(data.get(key) != value for key, value in expected.items()):
                return None

            opened_binary = _open_regular_file_at(
                binary_name,
                binary,
                binary_dir_fd,
                metadata_only=not verify_integrity,
            )
            if opened_binary is None:
                return None
            binary_fd, binary_info = opened_binary
            try:
                if not os.access(
                    binary_name,
                    os.X_OK,
                    dir_fd=binary_dir_fd,
                    follow_symlinks=False,
                ):
                    return None
                binary_size = binary_info.st_size
                if binary_size <= 0 or binary_size > _MAX_BINARY_BYTES:
                    raise ArtifactError(f"installed binary has an invalid size: {binary}")
                if data.get("binary_size_bytes") != binary_size:
                    raise ArtifactError(
                        f"installed binary size does not match its receipt: {binary}"
                    )
                expected_binary_sha = data.get("binary_sha256")
                if not isinstance(expected_binary_sha, str) or not _SHA256.fullmatch(
                    expected_binary_sha
                ):
                    return None
                if verify_integrity and _sha256_fd(binary_fd) != expected_binary_sha:
                    raise ArtifactError(f"installed binary SHA-256 mismatch: {binary}")
                return binary, data
            finally:
                os.close(binary_fd)
        finally:
            os.close(binary_dir_fd)
    finally:
        os.close(target_fd)


def component_install_evidence(
    project_root: Path,
    component_id: str,
    *,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> ComponentInstallEvidence | None:
    """Return validated executable identity and digests for one installed component."""
    manifest = load_manifest(manifest_path)
    component = _component(manifest, component_id)
    _safe_segment(component_id)
    _safe_segment(component["version"])
    architecture = linux_architecture(system, machine)
    artifact = _artifact_for(component, architecture)
    root = _project_root(project_root)
    version_root = _existing_directory_chain(
        root, (".state", "components", component_id, component["version"])
    )
    if version_root is None:
        return None
    target = version_root / architecture.replace("/", "_")
    installed = _installed_binary(target, component_id, component["version"], architecture, artifact)
    if installed is None:
        return None
    binary, receipt = installed
    return ComponentInstallEvidence(
        binary=binary,
        version=component["version"],
        artifact_sha256=artifact["sha256"],
        binary_sha256=receipt["binary_sha256"],
    )


def component_install_status(
    project_root: Path,
    component_id: str,
    *,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> Path | None:
    """Return the installed executable path after full receipt and binary verification."""
    evidence = component_install_evidence(
        project_root,
        component_id,
        manifest_path=manifest_path,
        system=system,
        machine=machine,
    )
    return evidence.binary if evidence is not None else None


def install_component(
    project_root: Path,
    component_id: str,
    *,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> Path:
    """Install one verified candidate without activating or qualifying it."""
    import shutil
    import tempfile

    manifest = load_manifest(manifest_path)
    component = _component(manifest, component_id)
    _safe_segment(component_id)
    _safe_segment(component["version"])
    architecture = linux_architecture(system, machine)
    artifact = _artifact_for(component, architecture)
    root = _project_root(project_root)

    version_root = _safe_directory_chain(
        root,
        (".state", "components", component_id, component["version"]),
    )
    target = version_root / architecture.replace("/", "_")
    existing = _installed_binary(target, component_id, component["version"], architecture, artifact)
    if existing is not None:
        return existing[0]
    if target.exists() or target.is_symlink():
        raise ArtifactError(
            f"installation path has no valid integrity receipt; refusing to overwrite: {target}"
        )

    stage = Path(tempfile.mkdtemp(prefix=".install-", dir=version_root))
    try:
        archive_path = stage / "artifact.tar.gz"
        _download_verified(
            artifact["url"],
            artifact["size_bytes"],
            artifact["sha256"],
            archive_path,
        )
        binary_name = _CANONICAL_EXECUTABLE[component_id]
        binary_dir = stage / "bin"
        binary_dir.mkdir(mode=0o700)
        binary_path = binary_dir / binary_name
        _extract_executable(archive_path, binary_path, _EXECUTABLES[component_id])
        archive_path.unlink()
        receipt = {
            "schema_version": 2,
            "component_id": component_id,
            "version": component["version"],
            "platform": architecture,
            "artifact_name": artifact["name"],
            "artifact_sha256": artifact["sha256"],
            "binary_path": f"bin/{binary_name}",
            "binary_size_bytes": binary_path.stat().st_size,
            "binary_sha256": _sha256_file(binary_path),
        }
        receipt_path = stage / "install.json"
        with receipt_path.open("x", encoding="utf-8") as output:
            json.dump(receipt, output, sort_keys=True, separators=(",", ":"))
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        receipt_path.chmod(0o600)
        os.replace(stage, target)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    installed = _installed_binary(target, component_id, component["version"], architecture, artifact)
    if installed is None:
        raise ArtifactError("installed candidate failed its post-install receipt check")
    return installed[0]


def component_inventory(
    project_root: Path,
    *,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
    verify_integrity: bool = True,
) -> list[dict[str, Any]]:
    manifest = load_manifest(manifest_path)
    root = _project_root(project_root)
    architecture = linux_architecture(system, machine)
    state_components_root = _existing_directory_chain(root, (".state", "components"))
    inventory: list[dict[str, Any]] = []
    for component in manifest["components"]:
        component_id = component["id"]
        _safe_segment(component_id)
        _safe_segment(component["version"])
        binary = None
        if component_id in _EXECUTABLES:
            artifact = _artifact_for(component, architecture)
            version_root = (
                _existing_directory_chain(
                    state_components_root, (component_id, component["version"])
                )
                if state_components_root is not None
                else None
            )
            if version_root is not None:
                target = version_root / architecture.replace("/", "_")
                installed = _installed_binary(
                    target,
                    component_id,
                    component["version"],
                    architecture,
                    artifact,
                    verify_integrity=verify_integrity,
                )
                binary = installed[0] if installed is not None else None
        inventory.append({
            "id": component_id,
            "name": component["name"],
            "version": component["version"],
            "integration": component["integration"],
            "status": component["status"],
            "qualification": component["verification"]["status"],
            "installed": binary is not None,
            "integrity_verified": binary is not None and verify_integrity,
            "binary": str(binary) if binary else None,
            "installation_model": "agent-side" if component_id == "superpowers" else "project-local",
        })
    return inventory
