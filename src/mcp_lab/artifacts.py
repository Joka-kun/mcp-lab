"""Install checksum-pinned upstream binaries into project-local state.

Only verified release archives are read. Archive paths are never extracted:
the installer copies one explicitly allowlisted regular-file member into a
versioned project-local directory and writes an installation receipt.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import stat
import threading
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from mcp_lab.components import load_manifest, trusted_component_artifacts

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
_HEALTH_ARGUMENTS = {
    "beads": ("version",),
    "openspec": ("--version",),
    "codebase-memory": ("--version",),
}
_ALLOWED_REDIRECT_HOSTS = {
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_SEGMENT = re.compile(r"^[a-z0-9][a-z0-9.+_-]{0,63}$")
_MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
_MAX_ARCHIVE_EXPANSION_BYTES = 1024 * 1024 * 1024
_MAX_BINARY_BYTES = 512 * 1024 * 1024
_MAX_RECEIPT_BYTES = 64 * 1024
_IO_CHUNK_BYTES = 1024 * 1024
_DOWNLOAD_ATTEMPTS = 3


class ArtifactError(RuntimeError):
    """A pinned artifact could not be installed safely."""


class _ArtifactPolicyError(ArtifactError):
    """A deterministic download policy violation that retrying cannot fix."""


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


def _artifact_for(
    component: dict[str, Any], architecture: str, version: str | None = None
) -> dict[str, Any]:
    selected_version = version or component.get("version")
    artifacts = (
        component.get("artifacts")
        if selected_version == component.get("version")
        else trusted_component_artifacts(component, selected_version)
    )
    artifact = artifacts.get(architecture) if isinstance(artifacts, dict) else None
    if not isinstance(artifact, dict):
        raise ArtifactError(
            f"{component['id']} version {selected_version} has no trusted artifact for {architecture}"
        )
    if type(artifact.get("size_bytes")) is not int or artifact["size_bytes"] <= 0:
        raise ArtifactError(f"{component['id']} artifact has an invalid pinned size")
    if not isinstance(artifact.get("sha256"), str) or not _SHA256.fullmatch(artifact["sha256"]):
        raise ArtifactError(f"{component['id']} artifact has an invalid SHA-256 pin")
    if not isinstance(artifact.get("url"), str):
        raise ArtifactError(f"{component['id']} artifact URL is missing")
    if not isinstance(artifact.get("name"), str) or not artifact["name"].endswith(".tar.gz"):
        raise ArtifactError(f"{component['id']} must use a pinned .tar.gz release archive")
    return artifact


def _active_version(root: Path, component: dict[str, Any], architecture: str) -> str:
    """Resolve an activated version only when SQLite and the trusted catalog agree."""
    from mcp_lab.state import default_state_dir, get_component_activation

    database = default_state_dir() / "state.sqlite3"
    if not database.is_file() or database.is_symlink():
        return component["version"]
    activation = get_component_activation(root, component["id"])
    if activation is None:
        return component["version"]
    version = activation["active_version"]
    artifact = _artifact_for(component, architecture, version)
    if activation["active_artifact_sha256"] != artifact["sha256"]:
        raise ArtifactError("active component identity does not match the trusted version catalog")
    return version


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
    last_error: ArtifactError | None = None
    last_cause: BaseException | None = None
    for _attempt in range(_DOWNLOAD_ATTEMPTS):
        if destination.exists():
            destination.unlink()
        digest = hashlib.sha256()
        received = 0
        try:
            with urlopen(request, timeout=60) as response:
                final_host = urlsplit(response.geturl()).hostname
                if final_host not in _ALLOWED_REDIRECT_HOSTS:
                    raise _ArtifactPolicyError(
                        f"release redirected to an untrusted host: {final_host}"
                    )
                with destination.open("xb") as output:
                    while True:
                        chunk = response.read(_IO_CHUNK_BYTES)
                        if not chunk:
                            break
                        received += len(chunk)
                        if received > expected_size or received > _MAX_ARCHIVE_BYTES:
                            raise _ArtifactPolicyError(
                                "download exceeded the pinned archive size"
                            )
                        digest.update(chunk)
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
            if received != expected_size:
                raise ArtifactError(
                    f"artifact size mismatch: expected {expected_size}, received {received}"
                )
            if digest.hexdigest() != expected_sha256:
                raise ArtifactError("artifact SHA-256 does not match the pinned digest")
            return
        except _ArtifactPolicyError:
            # Deterministic policy violations never retry.
            raise
        except ArtifactError as exc:
            # A truncated or mismatched download retries against the same
            # pinned URL; the manifest remains the only trust source.
            last_error = exc
            last_cause = exc
        except Exception as exc:
            last_error = ArtifactError(
                f"could not download pinned artifact: {type(exc).__name__}"
            )
            last_cause = exc
    raise ArtifactError(
        f"could not download pinned artifact after {_DOWNLOAD_ATTEMPTS} attempts: {last_error}"
    ) from last_cause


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

    matches: list[tarfile.TarInfo] = []
    expanded_bytes = 0
    try:
        with tarfile.open(archive_path, mode="r:gz") as archive:
            for index, member in enumerate(archive):
                if index >= 10000:
                    raise ArtifactError("archive contains too many entries")
                if type(member.size) is not int or member.size < 0:
                    raise ArtifactError("archive contains an invalid member size")
                expanded_bytes += member.size
                if expanded_bytes > _MAX_ARCHIVE_EXPANSION_BYTES:
                    raise ArtifactError("archive declared expanded size exceeds the installer limit")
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


# Installed binaries are immutable between component updates in the normal
# deployment model. Keep a small process-local digest cache so repeated Beads
# operations do not reread a 50 MiB executable. The key includes inode, size,
# mode, owner, mtime and ctime; replacing or modifying a binary invalidates it.
# The first verification in every process still hashes the complete file.
_BINARY_DIGEST_CACHE_MAX = 128
_BINARY_DIGEST_CACHE: OrderedDict[tuple[object, ...], str] = OrderedDict()
_BINARY_DIGEST_CACHE_LOCK = threading.Lock()


def _binary_stat_identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_mode,
        info.st_uid,
        info.st_gid,
    )


def _sha256_fd(descriptor: int) -> str:
    digest = hashlib.sha256()
    while chunk := os.read(descriptor, _IO_CHUNK_BYTES):
        digest.update(chunk)
    return digest.hexdigest()


def _clear_binary_digest_cache() -> None:
    """Clear the process-local installed-binary digest cache (tests only)."""
    with _BINARY_DIGEST_CACHE_LOCK:
        _BINARY_DIGEST_CACHE.clear()


def _verified_binary_sha256(path: Path) -> str:
    """Verify a regular executable, reusing a digest only for the same file identity."""
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise ArtifactError(f"cannot safely open installed binary: {path}") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ArtifactError(f"installed binary is not a regular file: {path}")
        identity = _binary_stat_identity(before)
        try:
            path_identity = _binary_stat_identity(os.stat(path, follow_symlinks=False))
        except OSError as exc:
            raise ArtifactError(f"installed binary changed during integrity verification: {path}") from exc
        if path_identity != identity:
            raise ArtifactError(f"installed binary changed during integrity verification: {path}")

        key = (str(path), *identity)
        with _BINARY_DIGEST_CACHE_LOCK:
            cached = _BINARY_DIGEST_CACHE.get(key)
            if cached is not None:
                after = os.fstat(descriptor)
                try:
                    current_identity = _binary_stat_identity(os.stat(path, follow_symlinks=False))
                except OSError as exc:
                    raise ArtifactError(
                        f"installed binary changed during integrity verification: {path}"
                    ) from exc
                if _binary_stat_identity(after) != identity or current_identity != identity:
                    raise ArtifactError(f"installed binary changed during integrity verification: {path}")
                _BINARY_DIGEST_CACHE.move_to_end(key)
                return cached

            digest = _sha256_fd(descriptor)
            after = os.fstat(descriptor)
            try:
                current_identity = _binary_stat_identity(os.stat(path, follow_symlinks=False))
            except OSError as exc:
                raise ArtifactError(f"installed binary changed during integrity verification: {path}") from exc
            if _binary_stat_identity(after) != identity or current_identity != identity:
                raise ArtifactError(f"installed binary changed during integrity verification: {path}")
            _BINARY_DIGEST_CACHE[key] = digest
            if len(_BINARY_DIGEST_CACHE) > _BINARY_DIGEST_CACHE_MAX:
                _BINARY_DIGEST_CACHE.popitem(last=False)
            return digest
    finally:
        os.close(descriptor)


def _installed_binary(
    target: Path,
    component_id: str,
    version: str,
    architecture: str,
    artifact: dict[str, Any],
    *,
    verify_integrity: bool = True,
) -> tuple[Path, dict[str, Any]] | None:
    if target.is_symlink():
        raise ArtifactError(f"refusing symlinked component installation: {target}")
    if not target.exists():
        return None
    binary_name = _CANONICAL_EXECUTABLE[component_id]
    binary_dir = target / "bin"
    binary = binary_dir / binary_name
    receipt = target / "install.json"
    if binary_dir.is_symlink() or binary.is_symlink() or receipt.is_symlink():
        raise ArtifactError(f"refusing symlink inside component installation: {target}")
    if not binary_dir.is_dir() or not receipt.is_file():
        return None
    try:
        if receipt.stat().st_size > _MAX_RECEIPT_BYTES:
            return None
        data = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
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
    if not binary.is_file() or not os.access(binary, os.X_OK):
        return None
    binary_size = binary.stat().st_size
    if binary_size <= 0 or binary_size > _MAX_BINARY_BYTES:
        raise ArtifactError(f"installed binary has an invalid size: {binary}")
    if data.get("binary_size_bytes") != binary_size:
        raise ArtifactError(f"installed binary size does not match its receipt: {binary}")
    expected_binary_sha = data.get("binary_sha256")
    if not isinstance(expected_binary_sha, str) or not _SHA256.fullmatch(expected_binary_sha):
        return None
    if verify_integrity and _verified_binary_sha256(binary) != expected_binary_sha:
        raise ArtifactError(f"installed binary SHA-256 mismatch: {binary}")
    return binary, data


def _bundled_components() -> Path | None:
    configured = os.environ.get("MCP_LAB_BUNDLED_COMPONENTS_DIR")
    if not configured:
        return None
    directory = Path(configured)
    if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
        raise ArtifactError("bundled components path must identify a real, absolute directory")
    return directory


def _project_components_root(project_root: Path) -> Path | None:
    """Resolve the selected project's component payload root without following links."""
    return _existing_directory_chain(project_root, (".state", "components"))


def _legacy_components_root() -> Path | None:
    """Return the old registry-side component directory when it is safe to inspect."""
    from mcp_lab.state import default_state_dir

    state_root = default_state_dir()
    try:
        info = state_root.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ArtifactError(f"cannot inspect legacy component state: {state_root}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return None
    return _existing_directory_chain(state_root, ("components",))


def _find_installed(
    components_root: Path | None, component_id: str, version: str, architecture: str,
    artifact: dict[str, Any], *, verify_integrity: bool = True,
) -> tuple[Path, dict[str, Any]] | None:
    if components_root is None:
        return None
    target = _existing_directory_chain(components_root, (component_id, version))
    if target is None:
        return None
    return _installed_binary(
        target / architecture.replace("/", "_"), component_id, version, architecture, artifact,
        verify_integrity=verify_integrity,
    )


def component_install_evidence(
    project_root: Path,
    component_id: str,
    *,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
    version: str | None = None,
) -> ComponentInstallEvidence | None:
    """Return validated executable identity and digests for one installed component."""
    manifest = load_manifest(manifest_path)
    component = _component(manifest, component_id)
    _safe_segment(component_id)
    root = _project_root(project_root)
    architecture = linux_architecture(system, machine)
    selected_version = version or _active_version(root, component, architecture)
    _safe_segment(selected_version)
    artifact = _artifact_for(component, architecture, selected_version)
    installed = _find_installed(_bundled_components(), component_id, selected_version, architecture, artifact)
    if installed is None:
        local = _project_components_root(root)
        installed = _find_installed(local, component_id, selected_version, architecture, artifact)
    if installed is None:
        installed = _find_installed(
            _legacy_components_root(), component_id, selected_version, architecture, artifact,
        )
    if installed is None:
        return None
    binary, receipt = installed
    return ComponentInstallEvidence(
        binary=binary,
        version=selected_version,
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
    version: str | None = None,
) -> Path | None:
    """Return the installed executable path after full receipt and binary verification."""
    evidence = component_install_evidence(
        project_root,
        component_id,
        manifest_path=manifest_path,
        system=system,
        machine=machine,
        version=version,
    )
    return evidence.binary if evidence is not None else None


def component_health(
    project_root: Path,
    component_id: str,
    *,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    """Verify one installed component and run its fixed, bounded version probe."""
    from mcp_lab._process import ProcessRunnerError, run_bounded_process

    root = _project_root(project_root)
    evidence = component_install_evidence(
        root,
        component_id,
        manifest_path=manifest_path,
        system=system,
        machine=machine,
        version=version,
    )
    if evidence is None:
        return {
            "component": component_id,
            "expected_version": None,
            "status": "not_installed",
        }

    arguments = _HEALTH_ARGUMENTS.get(component_id)
    if arguments is None:
        raise ArtifactError(f"component has no supported health probe: {component_id}")
    environment = {"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"}
    try:
        result = run_bounded_process(
            (str(evidence.binary), *arguments),
            cwd=root,
            environment=environment,
            timeout_seconds=15,
            max_total_output_bytes=8192,
            max_stream_output_bytes=8192,
        )
    except ProcessRunnerError as exc:
        return {
            "component": component_id,
            "expected_version": evidence.version,
            "status": "unhealthy",
            "reason": exc.kind,
        }

    output = f"{result.stdout}\n{result.stderr}"
    if result.returncode == 0 and evidence.version in output:
        return {
            "component": component_id,
            "expected_version": evidence.version,
            "status": "healthy",
        }
    return {
        "component": component_id,
        "expected_version": evidence.version,
        "status": "unhealthy",
        "reason": "version_mismatch" if result.returncode == 0 else "nonzero_exit",
    }


def activate_component(
    project_root: Path,
    component_id: str,
    version: str,
    *,
    confirm: bool = False,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> dict[str, Any]:
    """Activate a catalogued version only after its fixed health probe succeeds."""
    if confirm is not True:
        raise ArtifactError("component activation requires explicit confirmation")
    manifest = load_manifest(manifest_path)
    component = _component(manifest, component_id)
    architecture = linux_architecture(system, machine)
    artifact = _artifact_for(component, architecture, version)
    root = _project_root(project_root)
    from mcp_lab.state import activate_component_version, get_component_activation

    prior = get_component_activation(root, component_id)
    expected_active = (
        (prior["active_version"], prior["active_artifact_sha256"])
        if prior is not None
        else None
    )
    evidence = component_install_evidence(
        root, component_id, manifest_path=manifest_path, system=system, machine=machine, version=version
    )
    if evidence is None or evidence.artifact_sha256 != artifact["sha256"]:
        raise ArtifactError("component candidate is not installed from the trusted catalog")
    health = component_health(
        root, component_id, manifest_path=manifest_path, system=system, machine=machine, version=version
    )
    if health["status"] != "healthy":
        raise ArtifactError(f"component activation refused: health probe failed ({health.get('reason', health['status'])})")
    activate_component_version(
        root, component_id, version, artifact["sha256"], expected_active=expected_active
    )
    return health


def rollback_component(
    project_root: Path,
    component_id: str,
    *,
    confirm: bool = False,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> dict[str, Any]:
    """Restore the previous catalogued and healthy component version after confirmation."""
    if confirm is not True:
        raise ArtifactError("component rollback requires explicit confirmation")
    from mcp_lab.state import get_component_activation

    root = _project_root(project_root)
    activation = get_component_activation(root, component_id)
    if activation is None or activation["previous_version"] is None:
        raise ArtifactError("component has no previous activation to roll back to")
    previous_version = activation["previous_version"]
    manifest = load_manifest(manifest_path)
    component = _component(manifest, component_id)
    architecture = linux_architecture(system, machine)
    previous_artifact = _artifact_for(component, architecture, previous_version)
    if activation["previous_artifact_sha256"] != previous_artifact["sha256"]:
        raise ArtifactError("previous component identity does not match the trusted version catalog")
    result = activate_component(
        root,
        component_id,
        previous_version,
        confirm=True,
        manifest_path=manifest_path,
        system=system,
        machine=machine,
    )
    if result["expected_version"] != previous_version:
        raise ArtifactError("component rollback identity changed during activation")
    return result


@contextmanager
def _installation_lock(target: Path) -> Iterator[None]:
    """Serialize one component/platform install across processes without following symlinks."""
    try:
        import fcntl
    except ImportError as exc:
        raise ArtifactError("safe component installation locking requires Linux flock support") from exc

    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if not nofollow or not hasattr(os, "getuid"):
        raise ArtifactError("safe component installation locking is unavailable on this platform")

    lock_path = target.parent / f".{target.name}.install.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | nofollow
    try:
        descriptor = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        raise ArtifactError("could not safely open component installation lock") from exc

    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ArtifactError("component installation lock has unsafe ownership or permissions")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError as exc:
            raise ArtifactError("could not acquire component installation lock") from exc
        yield
    finally:
        os.close(descriptor)


def install_component(
    project_root: Path,
    component_id: str,
    *,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
    version: str | None = None,
) -> Path:
    """Install one verified candidate without activating or qualifying it."""
    import shutil
    import tempfile

    manifest = load_manifest(manifest_path)
    component = _component(manifest, component_id)
    _safe_segment(component_id)
    selected_version = version or component["version"]
    _safe_segment(selected_version)
    architecture = linux_architecture(system, machine)
    artifact = _artifact_for(component, architecture, selected_version)
    root = _project_root(project_root)

    bundled = _find_installed(_bundled_components(), component_id, selected_version, architecture, artifact)
    if bundled is not None:
        return bundled[0]
    local = _find_installed(
        _project_components_root(root), component_id, selected_version, architecture, artifact,
    )
    if local is not None:
        return local[0]
    legacy = _find_installed(
        _legacy_components_root(), component_id, selected_version, architecture, artifact,
    )
    if legacy is not None:
        return legacy[0]

    version_root = _safe_directory_chain(
        root,
        (".state", "components", component_id, selected_version),
    )
    target = version_root / architecture.replace("/", "_")
    with _installation_lock(target):
        existing = _installed_binary(target, component_id, selected_version, architecture, artifact)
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
                "version": selected_version,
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
        installed = _installed_binary(target, component_id, selected_version, architecture, artifact)
        if installed is None:
            raise ArtifactError("installed candidate failed its post-install receipt check")
        return installed[0]



_INTEGRITY_VERIFIED = "verified"
_INTEGRITY_MISMATCH = "mismatch"
_INTEGRITY_UNAVAILABLE = "unavailable"

# Process-local digest cache for vendored skill files, keyed by the same file
# identity used for binaries; replacing or modifying a skill invalidates it.
_SKILL_BLOB_CACHE_MAX = 256
_SKILL_BLOB_CACHE: OrderedDict[tuple[object, ...], str] = OrderedDict()
_SKILL_BLOB_CACHE_LOCK = threading.Lock()


def _clear_skill_blob_cache() -> None:
    """Clear the process-local vendored-skill blob cache (tests only)."""
    with _SKILL_BLOB_CACHE_LOCK:
        _SKILL_BLOB_CACHE.clear()


def _git_blob_sha(data: bytes) -> str:
    """Git blob object identifier: SHA-1 over the blob header and content."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _read_fd_all(descriptor: int) -> bytes:
    chunks = []
    while chunk := os.read(descriptor, _IO_CHUNK_BYTES):
        chunks.append(chunk)
    return b"".join(chunks)


def _verified_skill_blob_sha(path: Path) -> str:
    """Hash one vendored skill file, reusing a digest only for the same identity."""
    flags = (os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0))
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise ArtifactError(f"cannot safely open vendored skill: {path}") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ArtifactError(f"vendored skill is not a regular file: {path}")
        identity = _binary_stat_identity(before)
        key = (str(path), *identity)
        with _SKILL_BLOB_CACHE_LOCK:
            digest = _SKILL_BLOB_CACHE.get(key)
            if digest is None:
                digest = _git_blob_sha(_read_fd_all(descriptor))
            after = os.fstat(descriptor)
            try:
                path_identity = _binary_stat_identity(os.stat(path, follow_symlinks=False))
            except OSError as exc:
                raise ArtifactError(f"vendored skill changed during integrity verification: {path}") from exc
            if _binary_stat_identity(after) != identity or path_identity != identity:
                raise ArtifactError(f"vendored skill changed during integrity verification: {path}")
            _SKILL_BLOB_CACHE[key] = digest
            _SKILL_BLOB_CACHE.move_to_end(key)
            if len(_SKILL_BLOB_CACHE) > _SKILL_BLOB_CACHE_MAX:
                _SKILL_BLOB_CACHE.popitem(last=False)
            return digest
    finally:
        os.close(descriptor)


def _superpowers_integrity(component: dict[str, Any]) -> dict[str, Any]:
    """Verify the agent-side Superpowers bundle by its pinned Git blob SHAs."""
    package_dir = Path(__file__).resolve().parent
    skills = component.get("skills") or []
    if not skills:
        return {"state": _INTEGRITY_UNAVAILABLE, "component": "superpowers",
                "reason": "no pinned skills in the manifest"}
    for skill in skills:
        path = package_dir / skill["path"]
        if not path.is_file():
            return {"state": _INTEGRITY_UNAVAILABLE, "component": "superpowers",
                    "reason": f"missing vendored skill: {skill['id']}"}
        if _verified_skill_blob_sha(path) != skill["blob_sha"]:
            return {"state": _INTEGRITY_MISMATCH, "component": "superpowers",
                    "reason": f"vendored skill blob SHA mismatch: {skill['id']}"}
    return {"state": _INTEGRITY_VERIFIED, "component": "superpowers",
            "version": component.get("version"), "commit": component.get("commit"),
            "skills": len(skills)}


class _ComponentScan:
    """Reuse receipt and activation reads only within one combined report."""

    def __init__(self) -> None:
        self.versions: dict[tuple[Path, str, str], str] = {}
        self.installations: dict[tuple[object, ...], tuple[Path, dict[str, Any]] | None] = {}

    def active_version(self, root: Path, component: dict[str, Any], architecture: str) -> str:
        key = (root, component["id"], architecture)
        if key not in self.versions:
            self.versions[key] = _active_version(root, component, architecture)
        return self.versions[key]

    def find_installed(self, location: Path | None, component_id: str, version: str,
                       architecture: str, artifact: dict[str, Any], *,
                       verify_integrity: bool = False) -> tuple[Path, dict[str, Any]] | None:
        if verify_integrity:
            return _find_installed(location, component_id, version, architecture, artifact)
        key = (location, component_id, version, architecture, artifact["sha256"])
        if key not in self.installations:
            self.installations[key] = _find_installed(
                location, component_id, version, architecture, artifact, verify_integrity=False,
            )
        return self.installations[key]


def _component_integrity_from_manifest(
    project_root: Path,
    component_id: str,
    manifest: dict[str, Any],
    *,
    system: str | None = None,
    machine: str | None = None,
    scan: _ComponentScan | None = None,
) -> dict[str, Any]:
    """Return one component's real integrity state using a loaded manifest."""
    active = scan.active_version if scan is not None else _active_version
    find = scan.find_installed if scan is not None else _find_installed
    _safe_segment(component_id)
    if component_id == "superpowers":
        component = next(
            (item for item in manifest["components"] if item["id"] == "superpowers"), None,
        )
        if component is None:
            raise ArtifactError("unsupported Developer Ecosystem component: superpowers")
        return _superpowers_integrity(component)
    component = _component(manifest, component_id)
    root = _project_root(project_root)
    architecture = linux_architecture(system, machine)
    version = active(root, component, architecture)
    _safe_segment(version)
    artifact = _artifact_for(component, architecture, version)
    for location in (_bundled_components(), _project_components_root(root), _legacy_components_root()):
        if location is None:
            continue
        version_dir = location / component_id / version
        if not version_dir.is_dir() or version_dir.is_symlink():
            continue
        binary_path = (
            version_dir / architecture.replace("/", "_") / "bin" / _CANONICAL_EXECUTABLE[component_id]
        )
        if not binary_path.is_file():
            return {"state": _INTEGRITY_UNAVAILABLE, "component": component_id,
                    "reason": "installed binary file is missing"}
        try:
            installed = find(
                location, component_id, version, architecture, artifact, verify_integrity=False,
            )
        except ArtifactError:
            return {"state": _INTEGRITY_MISMATCH, "component": component_id,
                    "reason": "installation receipt or binary size is invalid"}
        if installed is None:
            return {"state": _INTEGRITY_MISMATCH, "component": component_id,
                    "reason": "installation does not match the pinned receipt"}
        binary, receipt = installed
        actual = _verified_binary_sha256(binary)
        if actual != receipt.get("binary_sha256"):
            return {"state": _INTEGRITY_MISMATCH, "component": component_id,
                    "reason": "installed binary SHA-256 mismatch"}
        return {"state": _INTEGRITY_VERIFIED, "component": component_id,
                "version": version, "binary_sha256": actual}
    return {"state": _INTEGRITY_UNAVAILABLE, "component": component_id,
            "reason": "no installed binary for the pinned version and architecture"}


def component_integrity(
    project_root: Path,
    component_id: str,
    *,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> dict[str, Any]:
    """Return the real integrity state of one Developer component.

    Binary components are verified by the SHA-256 of the installed executable
    against its pinned receipt; Superpowers is verified by the Git blob SHA of
    every pinned vendored skill. The result never depends on qualification or
    runtime health, and fails closed on any access or digest error.
    """
    manifest = load_manifest(manifest_path)
    return _component_integrity_from_manifest(
        project_root, component_id, manifest, system=system, machine=machine,
    )


def developer_components_integrity(
    project_root: Path,
    *,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> dict[str, Any]:
    """Aggregate the real integrity state of every Developer component."""
    return _aggregate_integrity(project_root, load_manifest(manifest_path), system=system, machine=machine)


def _aggregate_integrity(project_root: Path, manifest: dict[str, Any], *,
                         system: str | None = None, machine: str | None = None,
                         scan: _ComponentScan | None = None) -> dict[str, Any]:
    states: dict[str, dict[str, Any]] = {}
    for component in manifest["components"]:
        component_id = component["id"]
        try:
            states[component_id] = _component_integrity_from_manifest(
                project_root, component_id, manifest, system=system, machine=machine, scan=scan,
            )
        except (ArtifactError, OSError, ValueError) as exc:
            states[component_id] = {
                "state": _INTEGRITY_UNAVAILABLE, "component": component_id,
                "reason": f"integrity check failed: {exc}",
            }
    values = [item["state"] for item in states.values()]
    if _INTEGRITY_MISMATCH in values:
        status = "failed"
    elif values and all(value == _INTEGRITY_VERIFIED for value in values):
        status = "verified"
    else:
        status = "partial"
    return {"components": states, "status": status}


def component_inventory(
    project_root: Path,
    *,
    manifest_path: Path | None = None,
    system: str | None = None,
    machine: str | None = None,
    verify_integrity: bool = True,
) -> list[dict[str, Any]]:
    return _inventory(project_root, load_manifest(manifest_path), system=system, machine=machine,
                      verify_integrity=verify_integrity)


def _inventory(project_root: Path, manifest: dict[str, Any], *,
               system: str | None = None, machine: str | None = None,
               verify_integrity: bool = True, scan: _ComponentScan | None = None) -> list[dict[str, Any]]:
    active = scan.active_version if scan is not None else _active_version
    find = scan.find_installed if scan is not None else _find_installed
    root = _project_root(project_root)
    architecture = linux_architecture(system, machine)
    bundled = _bundled_components()
    project_components_root = _project_components_root(root)
    legacy_components_root = None
    legacy_checked = False
    inventory: list[dict[str, Any]] = []
    for component in manifest["components"]:
        component_id = component["id"]
        _safe_segment(component_id)
        active_version = active(root, component, architecture) if component_id in _EXECUTABLES else component["version"]
        _safe_segment(active_version)
        binary = None
        if component_id in _EXECUTABLES:
            artifact = _artifact_for(component, architecture, active_version)
            for location in (bundled, project_components_root):
                installed = find(
                    location, component_id, active_version, architecture, artifact,
                    verify_integrity=verify_integrity,
                )
                if installed is not None:
                    binary = str(installed[0])
                    break
            if binary is None:
                if not legacy_checked:
                    legacy_components_root = _legacy_components_root()
                    legacy_checked = True
                installed = find(
                    legacy_components_root, component_id, active_version, architecture, artifact,
                    verify_integrity=verify_integrity,
                )
                if installed is not None:
                    binary = str(installed[0])
        inventory.append({
            "id": component_id,
            "name": component["name"],
            "version": active_version,
            "candidate_version": component["version"],
            "integration": component["integration"],
            "status": component["status"],
            "qualification": component["verification"]["status"],
            "installed": binary is not None,
            "integrity_verified": binary is not None and verify_integrity,
            "binary": str(binary) if binary else None,
            "installation_model": "agent-side" if component_id == "superpowers" else "project-local",
        })
    return inventory


def component_snapshot(project_root: Path, *, manifest_path: Path | None = None,
                       system: str | None = None, machine: str | None = None
                       ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return inventory and real integrity from one request-local scan.

    Keep each traversal's fallback and fail-closed rules; share only the
    underlying successful lookup results, never a cross-request digest claim.
    """
    manifest = load_manifest(manifest_path)
    scan = _ComponentScan()
    integrity = _aggregate_integrity(project_root, manifest, system=system, machine=machine, scan=scan)
    inventory = _inventory(project_root, manifest, system=system, machine=machine,
                           verify_integrity=False, scan=scan)
    return inventory, integrity
