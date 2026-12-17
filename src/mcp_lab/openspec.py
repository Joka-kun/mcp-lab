"""Bounded native OpenSpec lifecycle operations for registered workspaces."""
from __future__ import annotations

import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
from contextlib import contextmanager
import secrets
import tempfile

from mcp_lab import spec_storage
from mcp_lab.state import guarded_operation
from typing import Sequence

from mcp_lab._process import ProcessResult, ProcessRunnerError, run_bounded_process
from mcp_lab.artifacts import component_install_status
from mcp_lab.state import WorkspaceResolutionError, private_state_dir, resolve_workspace

_ITEM_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_MAX_OUTPUT_BYTES = 1_000_000
_DEFAULT_TIMEOUT_SECONDS = 30
_ARCHIVE_TIMEOUT_SECONDS = 120
_MAX_ARCHIVE_SCAN_ENTRIES = 4096
_MAX_ARCHIVE_SCAN_DEPTH = 32


class OpenSpecError(RuntimeError):
    """A bounded native OpenSpec operation could not be completed safely."""

    def __init__(self, message: str, *, code: str = "operation_failed") -> None:
        super().__init__(message)
        self.code = code


def _validate_item_name(value: str) -> str:
    if not isinstance(value, str) or not _ITEM_NAME.fullmatch(value):
        raise OpenSpecError("OpenSpec item names must be lowercase kebab-case without paths or options")
    return value


def _source_root(workspace_id: str) -> Path:
    try:
        _, root = resolve_workspace(workspace_id)
    except WorkspaceResolutionError as exc:
        raise OpenSpecError(str(exc), code="workspace_unavailable") from exc
    return root


def _select(workspace_id: str, source: Path) -> Path | None:
    try:
        return spec_storage.select(workspace_id, source)
    except spec_storage.StorageError as exc:
        code = "metadata_inaccessible" if exc.status == "permission_denied" else "metadata_unsafe"
        raise OpenSpecError(str(exc), code=code) from exc


def _workspace_root(workspace_id: str) -> Path:
    root = _select(workspace_id, _source_root(workspace_id))
    if root is None:
        raise OpenSpecError("OpenSpec is not initialized", code="metadata_missing")
    return root


def _child_environment() -> dict[str, str]:
    allowed = (
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
    )
    environment = {key: os.environ[key] for key in allowed if os.environ.get(key)}
    # The executable is absolute; never let a caller-controlled PATH select
    # helpers if the native CLI invokes any child tools.
    environment["PATH"] = os.defpath
    environment.update(
        {
            "CI": "true",
            "NO_COLOR": "1",
            "OPENSPEC_NO_UPDATE_CHECK": "1",
            "DO_NOT_TRACK": "1",
        }
    )
    return environment


def _run_native(
    executable: Path,
    arguments: Sequence[str],
    *,
    cwd: Path,
    environment: dict[str, str],
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    max_output_bytes: int = _MAX_OUTPUT_BYTES,
) -> ProcessResult:
    if isinstance(arguments, (str, bytes)) or not arguments:
        raise OpenSpecError("invalid native OpenSpec argument vector")
    try:
        return run_bounded_process(
            [str(executable), *arguments],
            cwd=cwd,
            environment=environment,
            timeout_seconds=timeout_seconds,
            max_total_output_bytes=max_output_bytes,
        )
    except ProcessRunnerError as exc:
        if exc.kind == "timeout":
            raise OpenSpecError(f"OpenSpec command exceeded {timeout_seconds:g}s deadline", code="timeout") from exc
        if exc.kind == "output_limit":
            raise OpenSpecError(
                f"OpenSpec command exceeded the {max_output_bytes}-byte output limit", code="output_limit",
            ) from exc
        if exc.kind == "start":
            raise OpenSpecError(f"could not start the pinned OpenSpec executable: {exc}", code="start_failed") from exc
        raise OpenSpecError(f"OpenSpec process failed: {exc}") from exc


def _directory_identity(path: Path, label: str) -> tuple[str, int, int, int, int]:
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise OpenSpecError(f"{label} is missing or unsafe", code="metadata_missing") from exc
    except PermissionError as exc:
        raise OpenSpecError(f"{label} is missing or unsafe", code="metadata_inaccessible") from exc
    except OSError as exc:
        raise OpenSpecError(f"{label} is missing or unsafe", code="metadata_unsafe") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise OpenSpecError(f"{label} is missing or unsafe", code="metadata_unsafe")
    return str(path), info.st_dev, info.st_ino, info.st_nlink, 0


def _optional_directory_identity(path: Path, label: str) -> tuple[str, int, int, int, int]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return str(path), 0, 0, 0, 0
    except PermissionError as exc:
        raise OpenSpecError(f"{label} is unsafe", code="metadata_inaccessible") from exc
    except OSError as exc:
        raise OpenSpecError(f"{label} is unsafe", code="metadata_unsafe") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise OpenSpecError(f"{label} is unsafe", code="metadata_unsafe")
    return str(path), info.st_dev, info.st_ino, info.st_nlink, 0


def _archive_target_identity(root: Path, change: str) -> tuple[tuple[str, int, int, int, int], ...]:
    """Bound and fingerprint every path that native archive may merge or move.

    Regular-file identities carry ``st_ctime_ns`` because some filesystems
    reuse the inode of a removed file for its replacement, which would make
    a device/inode/nlink-only fingerprint compare equal.
    """
    openspec_root = root / "openspec"
    changes_dir = openspec_root / "changes"
    change_dir = changes_dir / change
    identities = [
        _directory_identity(change_dir, f"active OpenSpec change {change}"),
        _optional_directory_identity(changes_dir / "archive", "OpenSpec changes/archive/ destination"),
    ]

    source_specs = change_dir / "specs"
    source_identity = _optional_directory_identity(source_specs, "active OpenSpec change specs/ tree")
    identities.append(source_identity)
    if source_identity[1] == 0:
        return tuple(sorted(identities))

    specs_root = openspec_root / "specs"
    pending = [(source_specs, specs_root, 0)]
    visited_entries = 0
    while pending:
        source_dir, target_dir, depth = pending.pop()
        try:
            with os.scandir(source_dir) as entries:
                for entry in entries:
                    visited_entries += 1
                    if visited_entries > _MAX_ARCHIVE_SCAN_ENTRIES:
                        raise OpenSpecError(
                            "active OpenSpec change specs/ tree exceeds "
                            f"the {_MAX_ARCHIVE_SCAN_ENTRIES}-entry safety limit"
                        )
                    source_info = entry.stat(follow_symlinks=False)
                    # Use one stat snapshot for both type and identity; DirEntry
                    # type predicates may reuse an older directory-entry type.
                    if stat.S_ISLNK(source_info.st_mode):
                        raise OpenSpecError("active OpenSpec change specs/ tree contains a symlink")
                    source = Path(entry.path)
                    target = target_dir / entry.name
                    try:
                        target_info = target.lstat()
                    except FileNotFoundError:
                        target_info = None
                    except OSError as exc:
                        raise OpenSpecError("OpenSpec destination spec target is unsafe") from exc

                    if stat.S_ISDIR(source_info.st_mode):
                        if depth >= _MAX_ARCHIVE_SCAN_DEPTH:
                            raise OpenSpecError(
                                "active OpenSpec change specs/ tree exceeds "
                                f"the {_MAX_ARCHIVE_SCAN_DEPTH}-level depth limit"
                            )
                        identities.append(
                            (str(source), source_info.st_dev, source_info.st_ino, source_info.st_nlink, 0)
                        )
                        if target_info is not None:
                            if not stat.S_ISDIR(target_info.st_mode):
                                raise OpenSpecError(
                                    "OpenSpec destination spec directory is not a real directory"
                                )
                            identities.append(
                                (str(target), target_info.st_dev, target_info.st_ino, target_info.st_nlink, 0)
                            )
                        else:
                            identities.append((str(target), 0, 0, 0, 0))
                        pending.append((source, target, depth + 1))
                    elif stat.S_ISREG(source_info.st_mode):
                        if source_info.st_nlink > 1:
                            raise OpenSpecError(
                                "active OpenSpec source spec file is hard-linked elsewhere"
                            )
                        identities.append(
                            (str(source), source_info.st_dev, source_info.st_ino, source_info.st_nlink, source_info.st_ctime_ns)
                        )
                        if target_info is not None and (
                            not stat.S_ISREG(target_info.st_mode) or target_info.st_nlink > 1
                        ):
                            raise OpenSpecError(
                                "OpenSpec destination spec file is not a private regular file"
                            )
                        if target_info is None:
                            identities.append((str(target), 0, 0, 0, 0))
                        else:
                            identities.append(
                                (str(target), target_info.st_dev, target_info.st_ino, target_info.st_nlink, target_info.st_ctime_ns)
                            )
                    else:
                        raise OpenSpecError(
                            "active OpenSpec change specs/ tree contains an unsupported file"
                        )
        except OSError as exc:
            raise OpenSpecError(
                "active OpenSpec change specs/ tree cannot be inspected safely"
            ) from exc
    # Directory enumeration order is filesystem-dependent; canonicalize the
    # bounded fingerprint so unchanged trees compare consistently.
    return tuple(sorted(identities))


def _workspace_identity(root: Path, *, required_change: str | None = None) -> tuple[tuple[str, int, int, int, int], ...]:
    openspec_root = root / "openspec"
    identities = [
        _directory_identity(root, "OpenSpec workspace"),
        _directory_identity(openspec_root, "workspace openspec/ directory"),
        _optional_directory_identity(openspec_root / "changes", "OpenSpec changes directory"),
        _optional_directory_identity(openspec_root / "specs", "OpenSpec specs/ directory"),
    ]
    if required_change is not None:
        identities.extend(_archive_target_identity(root, required_change))
    return tuple(identities)


@guarded_operation
def _run(
    project_root: Path,
    workspace_id: str,
    arguments: Sequence[str],
    *,
    manifest_path: Path | None = None,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    required_change: str | None = None,
    home: Path | None = None,
) -> ProcessResult:
    # Fingerprint the workspace and any archive merge targets on both sides
    # of binary lookup so replacement by another real directory/file is detected.
    initial_root = home or _workspace_root(workspace_id)
    initial_identity = _workspace_identity(initial_root, required_change=required_change)
    executable = component_install_status(
        project_root,
        "openspec",
        manifest_path=manifest_path,
    )
    if executable is None:
        raise OpenSpecError(
            "pinned OpenSpec is not installed in this MCP Lab state; "
            "run 'mcp-lab --root <MCP-Lab-root> components install openspec' first",
            code="component_missing",
        )
    current_identity = _workspace_identity(initial_root, required_change=required_change)
    if current_identity != initial_identity:
        raise OpenSpecError("registered workspace or archive targets changed during binary lookup", code="workspace_changed")
    return _run_native(
        executable,
        arguments,
        cwd=initial_root,
        environment=_child_environment(),
        timeout_seconds=timeout_seconds,
    )


@guarded_operation
def list_items(
    project_root: Path,
    workspace_id: str,
    *,
    specs: bool = False,
    sort: str = "recent",
    manifest_path: Path | None = None,
) -> ProcessResult:
    if sort not in {"recent", "name"}:
        raise OpenSpecError("OpenSpec sort must be recent or name", code="invalid_argument")
    home = _select(workspace_id, _source_root(workspace_id))
    if home is None:
        return ProcessResult(0, '{"specs":[]}' if specs else '{"changes":[]}', "")
    arguments = ["list", "--json", "--sort", sort]
    if specs:
        arguments.append("--specs")
    return _run(project_root, workspace_id, arguments, manifest_path=manifest_path, home=home)


def show_item(
    project_root: Path,
    workspace_id: str,
    item: str,
    *,
    item_type: str | None = None,
    manifest_path: Path | None = None,
) -> ProcessResult:
    name = _validate_item_name(item)
    if item_type not in {None, "change", "spec"}:
        raise OpenSpecError("OpenSpec type must be change or spec")
    arguments = ["show", name, "--json", "--no-interactive"]
    if item_type:
        arguments.extend(["--type", item_type])
    return _run(project_root, workspace_id, arguments, manifest_path=manifest_path)


def validate_item(
    project_root: Path,
    workspace_id: str,
    item: str,
    *,
    manifest_path: Path | None = None,
) -> ProcessResult:
    name = _validate_item_name(item)
    return _run(
        project_root,
        workspace_id,
        ["validate", name, "--strict", "--json", "--no-interactive"],
        manifest_path=manifest_path,
    )


@guarded_operation
def archive_change(
    project_root: Path,
    workspace_id: str,
    change: str,
    *,
    confirmed: bool,
    manifest_path: Path | None = None,
) -> ProcessResult:
    if confirmed is not True:
        raise OpenSpecError(
            "archiving merges delta specs and moves the change; review the workspace and pass --confirm"
        )
    name = _validate_item_name(change)
    source = _source_root(workspace_id)
    with _artifact_lock(source, "workspace"):
        root = _select(workspace_id, source)
        if root is None:
            raise OpenSpecError("OpenSpec is not initialized", code="metadata_missing")
        result = _run(
            project_root, workspace_id, ["archive", name, "--yes"], home=root,
            manifest_path=manifest_path, timeout_seconds=_ARCHIVE_TIMEOUT_SECONDS, required_change=name,
        )
        if result.returncode == 0 and root != source:
            spec_storage.snapshot(root)
        return result


_MAX_ARTIFACT_BYTES = 256 * 1024
_INSTRUCTIONS = {"create", "proposal", "specs", "design", "tasks", "apply", "archive"}


def _artifact_target(
    change: str,
    artifact: str,
    capability: str | None,
) -> tuple[tuple[str, ...], str, str]:
    name = _validate_item_name(change)
    if artifact in {"proposal", "design", "tasks"}:
        if capability is not None:
            raise OpenSpecError("capability is valid only for a spec_delta artifact")
        return (), f"{artifact}.md", f"openspec/changes/{name}/{artifact}.md"
    if artifact == "spec_delta":
        if capability is None:
            raise OpenSpecError("spec_delta requires a lowercase kebab-case capability")
        cap = _validate_item_name(capability)
        return (
            ("specs", cap),
            "spec.md",
            f"openspec/changes/{name}/specs/{cap}/spec.md",
        )
    raise OpenSpecError("artifact must be proposal, design, tasks or spec_delta")


def _open_child_directory(parent_fd: int, name: str, *, create: bool = False) -> int:
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,62}", name):
        raise OpenSpecError("unsafe OpenSpec directory segment")
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            raise OpenSpecError(f"OpenSpec directory is missing: {name}")
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
        try:
            return os.open(name, flags, dir_fd=parent_fd)
        except OSError as exc:
            raise OpenSpecError(f"OpenSpec directory is unsafe: {name}") from exc
    except OSError as exc:
        raise OpenSpecError(f"OpenSpec directory is unsafe: {name}") from exc


def _verify_write_directory(fd: int, expected: Path) -> None:
    """Detect a moved directory without redirecting the write away from its descriptor."""
    error = "OpenSpec artifact directory changed during write; retry from a fresh read"
    try:
        matches = os.path.samestat(os.fstat(fd), expected.lstat())
    except OSError as exc:
        raise OpenSpecError(error) from exc
    if not matches:
        raise OpenSpecError(error)


def _open_artifact_parent(
    root: Path, change: str, tail: tuple[str, ...] = (), *, create_tail: bool = False,
) -> int:
    """Validate change metadata on the same descriptor used to reach the artifact."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        current = os.open(root, flags)
    except OSError as exc:
        raise OpenSpecError("registered OpenSpec workspace is not a real directory") from exc
    try:
        for part in ("openspec", "changes", _validate_item_name(change)):
            next_fd = _open_child_directory(current, part)
            os.close(current)
            current = next_fd
        metadata = _read_at(current, ".openspec.yaml")
        if metadata is None:
            raise OpenSpecError("selected directory is not a native OpenSpec change")
        try:
            metadata.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise OpenSpecError("OpenSpec change metadata is not UTF-8") from exc
        if create_tail:
            _verify_write_directory(current, root / "openspec" / "changes" / change)
        for part in tail:
            next_fd = _open_child_directory(current, part, create=create_tail)
            os.close(current)
            current = next_fd
        return current
    except BaseException:
        os.close(current)
        raise


def _read_at(parent_fd: int, filename: str) -> bytes | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(filename, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise OpenSpecError("OpenSpec artifact is a symlink or cannot be opened safely") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OpenSpecError("OpenSpec artifact must be a private regular file")
        if info.st_size > _MAX_ARTIFACT_BYTES:
            raise OpenSpecError("OpenSpec artifact exceeds the 256 KiB safety limit")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, min(64 * 1024, _MAX_ARTIFACT_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > _MAX_ARTIFACT_BYTES:
                raise OpenSpecError("OpenSpec artifact exceeds the 256 KiB safety limit")
        return b"".join(chunks)
    finally:
        os.close(fd)


@contextmanager
def _artifact_lock(root: Path, relative_path: str):
    identity = hashlib.sha256((str(root) + "\0" + relative_path).encode("utf-8")).hexdigest()
    lock_path = private_state_dir() / f"openspec-artifact-{identity}.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        raise OpenSpecError("could not open the private OpenSpec artifact lock") from exc
    locked = False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OpenSpecError("OpenSpec artifact lock is not a private regular file")
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        locked = True
        yield
    finally:
        if locked:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _validate_change_directory(root: Path, change: str) -> None:
    os.close(_open_artifact_parent(root, change))


@guarded_operation
def read_artifact(
    workspace_id: str,
    change: str,
    artifact: str,
    *,
    capability: str | None = None,
) -> dict[str, object]:
    """Read one allowlisted OpenSpec artifact without following filesystem links."""
    root = _workspace_root(workspace_id)
    tail, filename, relative = _artifact_target(change, artifact, capability)
    parent_fd = _open_artifact_parent(root, change, tail)
    try:
        data = _read_at(parent_fd, filename)
    finally:
        os.close(parent_fd)
    if data is None:
        raise OpenSpecError(f"OpenSpec artifact does not exist: {relative}")
    if b"\x00" in data:
        raise OpenSpecError("OpenSpec artifact contains a NUL byte")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise OpenSpecError("OpenSpec artifact is not UTF-8 text") from exc
    return {
        "workspace_id": workspace_id,
        "change": change,
        "artifact": artifact,
        "capability": capability,
        "path": relative,
        "content": content,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
    }


@guarded_operation
def write_artifact(
    workspace_id: str,
    change: str,
    artifact: str,
    content: str,
    *,
    expected_sha256: str | None = None,
    capability: str | None = None,
) -> dict[str, object]:
    """Atomically create/update one allowlisted artifact with SHA-256 compare-and-swap."""
    source = _source_root(workspace_id)
    tail, filename, relative = _artifact_target(change, artifact, capability)
    if not isinstance(content, str) or not content.strip():
        raise OpenSpecError("OpenSpec artifact content must be non-empty UTF-8 text")
    try:
        payload = content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise OpenSpecError("OpenSpec artifact content is not valid UTF-8") from exc
    if len(payload) > _MAX_ARTIFACT_BYTES:
        raise OpenSpecError("OpenSpec artifact exceeds the 256 KiB safety limit")
    if b"\x00" in payload:
        raise OpenSpecError("OpenSpec artifact contains a NUL byte")
    if any(ord(character) < 32 and character not in "\n\r\t" for character in content):
        raise OpenSpecError("OpenSpec artifact contains unsupported control characters")
    if expected_sha256 is not None and (
        not isinstance(expected_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
    ):
        raise OpenSpecError("expected_sha256 must be a lowercase SHA-256 digest or null for create")

    # The change directory must already exist. Only the spec_delta subfolders
    # are created by this operation; it never scaffolds an unknown change.
    with _artifact_lock(source, "workspace"):
        root = _select(workspace_id, source)
        if root is None:
            raise OpenSpecError("OpenSpec is not initialized", code="metadata_missing")
        parent_fd = _open_artifact_parent(root, change, tail, create_tail=(artifact == "spec_delta"))
        temporary_name = f".mcp-lab-{secrets.token_hex(12)}.tmp"
        temporary_fd = None
        try:
            current = _read_at(parent_fd, filename)
            current_sha = hashlib.sha256(current).hexdigest() if current is not None else None
            if expected_sha256 is None and current is not None:
                raise OpenSpecError("OpenSpec artifact already exists; read it and supply expected_sha256 to update")
            if expected_sha256 is not None and current_sha != expected_sha256:
                raise OpenSpecError("OpenSpec artifact changed; refresh its content and expected_sha256")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                temporary_fd = os.open(temporary_name, flags, 0o600, dir_fd=parent_fd)
                offset = 0
                while offset < len(payload):
                    offset += os.write(temporary_fd, payload[offset:])
                os.fsync(temporary_fd)
            except OSError as exc:
                raise OpenSpecError("could not stage the OpenSpec artifact safely") from exc
            finally:
                if temporary_fd is not None:
                    os.close(temporary_fd)
                    temporary_fd = None
            # Recheck the compare-and-swap condition after staging and just
            # before the atomic rename, so a concurrent writer cannot be lost.
            latest = _read_at(parent_fd, filename)
            latest_sha = hashlib.sha256(latest).hexdigest() if latest is not None else None
            if latest_sha != expected_sha256:
                raise OpenSpecError("OpenSpec artifact changed during write; retry from a fresh read")
            _verify_write_directory(parent_fd, (root / relative).parent)
            os.replace(
                temporary_name,
                filename,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
            )
            os.fsync(parent_fd)
            written = _read_at(parent_fd, filename)
            if written != payload:
                raise OpenSpecError("OpenSpec artifact read-back did not match the written content")
        except BaseException:
            try:
                os.unlink(temporary_name, dir_fd=parent_fd)
            except OSError:
                pass
            raise
        finally:
            os.close(parent_fd)
        revision = spec_storage.snapshot(root) if root != source else None
    return {
        **({"spec_revision": revision} if revision else {}),
        "workspace_id": workspace_id,
        "change": change,
        "artifact": artifact,
        "capability": capability,
        "path": relative,
        "status": "created" if expected_sha256 is None else "updated",
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
    }


@guarded_operation
def create_change(
    project_root: Path,
    workspace_id: str,
    change: str,
    summary: str,
    *,
    manifest_path: Path | None = None,
) -> dict[str, object]:
    """Create one OpenSpec change using the pinned native CLI."""
    name = _validate_item_name(change)
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 512:
        raise OpenSpecError("change summary must contain 1-512 characters")
    if any(ord(character) < 32 and character not in "\n\r\t" for character in summary):
        raise OpenSpecError("change summary contains unsupported control characters")
    source = _source_root(workspace_id)
    with _artifact_lock(source, "workspace"):
        root = _select(workspace_id, source)
        if root is None:
            with tempfile.TemporaryDirectory(dir=private_state_dir()) as temp:
                stage = Path(temp) / "store"
                stage.mkdir(mode=0o700)
                spec_storage.scaffold(stage)
                result = _create_at(stage, project_root, workspace_id, name, summary, manifest_path)
                result["spec_revision"] = spec_storage.snapshot(stage, initialize=True)
                spec_storage.publish(workspace_id, source, stage)
                result["location"] = "external"
                return result
        result = _create_at(root, project_root, workspace_id, name, summary, manifest_path)
        if root != source:
            result["spec_revision"] = spec_storage.snapshot(root)
            result["location"] = "external"
        return result


def _create_at(root: Path, project_root: Path, workspace_id: str, name: str,
               summary: str, manifest_path: Path | None) -> dict[str, object]:
    change_dir = root / "openspec" / "changes" / name
    try:
        info = change_dir.lstat()
    except FileNotFoundError:
        info = None
    except OSError as exc:
        raise OpenSpecError("OpenSpec change path cannot be inspected safely") from exc
    if info is not None:
        if not stat.S_ISDIR(info.st_mode):
            raise OpenSpecError("OpenSpec change path is not a real directory")
        _validate_change_directory(root, name)
        return {"created": False, "change": name, "path": f"openspec/changes/{name}"}
    result = _run(
        project_root,
        workspace_id,
        ["new", "change", name, "--goal", summary.strip()], home=root,
        manifest_path=manifest_path,
    )
    if result.returncode:
        raise OpenSpecError(f"OpenSpec new change failed (exit {result.returncode}): {(result.stderr or result.stdout)[-2000:]}")
    try:
        created = change_dir.lstat()
    except OSError as exc:
        raise OpenSpecError("OpenSpec did not create the requested change directory") from exc
    if not stat.S_ISDIR(created.st_mode):
        raise OpenSpecError("OpenSpec created an unsafe change path")
    _validate_change_directory(root, name)
    return {
        "created": True,
        "change": name,
        "path": f"openspec/changes/{name}",
        "stdout": result.stdout[-4000:],
    }


@guarded_operation
def instructions(
    project_root: Path,
    workspace_id: str,
    artifact: str,
    *,
    change: str | None = None,
    manifest_path: Path | None = None,
) -> ProcessResult:
    """Return native OpenSpec instructions for the next authoring/apply step."""
    if artifact not in _INSTRUCTIONS:
        raise OpenSpecError("unsupported OpenSpec instructions artifact")
    arguments = ["instructions", artifact, "--json"]
    if artifact != "create":
        if change is None:
            raise OpenSpecError("a change name is required for this OpenSpec instruction")
        arguments.extend(["--change", _validate_item_name(change)])
    elif change is not None:
        raise OpenSpecError("the create instruction does not accept a change name")
    elif _select(workspace_id, _source_root(workspace_id)) is None:
        with tempfile.TemporaryDirectory(dir=private_state_dir()) as temp:
            spec_storage.scaffold(Path(temp))
            return _run(project_root, workspace_id, arguments, manifest_path=manifest_path, home=Path(temp))
    return _run(project_root, workspace_id, arguments, manifest_path=manifest_path)


@guarded_operation
def spec_evidence(workspace_id: str, change: str) -> dict[str, str]:
    """Bind the selected change and live specs without pinning unrelated drafts."""
    from mcp_lab.git import run_git

    source = _source_root(workspace_id)
    with _artifact_lock(source, "workspace"):
        root = _select(workspace_id, source)
        if root is None or root == source:
            return {}
        _validate_change_directory(root, _validate_item_name(change))
        paths = (f"openspec/changes/{change}", "openspec/specs", "openspec/config.yaml", "openspec/config.yml")
        def git(*args: str) -> str:
            return run_git(root, private_state_dir(), *args, exact_text=True,
                           environment={"GIT_CONFIG_GLOBAL": os.devnull}).strip()
        if git("status", "--porcelain", "--untracked-files=normal", "--", *paths):
            raise ValueError("uncommitted private OpenSpec data; reconcile the change first")
        revision = git("rev-parse", "HEAD")
        trees = git("ls-tree", revision, "--", *paths)
        if not any(line.endswith("\t" + paths[0]) for line in trees.splitlines()):
            raise ValueError("OpenSpec change is missing from private history")
        return {"spec_revision": revision, "spec_sha256": hashlib.sha256(trees.encode()).hexdigest()}


def check_spec_evidence(run: dict) -> None:
    if run.get("spec_change"):
        evidence = spec_evidence(run["workspace_id"], run["spec_change"])
        if run.get("spec_sha256") != evidence.get("spec_sha256"):
            raise ValueError("OpenSpec requirements changed; verify a new submission")
