"""Bounded native OpenSpec lifecycle operations for registered workspaces."""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
from typing import Sequence

from mcp_lab._process import ProcessResult, ProcessRunnerError, run_bounded_process
from mcp_lab.artifacts import component_install_status
from mcp_lab.state import WorkspaceResolutionError, resolve_workspace

_ITEM_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_MAX_OUTPUT_BYTES = 1_000_000
_DEFAULT_TIMEOUT_SECONDS = 30
_ARCHIVE_TIMEOUT_SECONDS = 120
_MAX_ARCHIVE_SCAN_ENTRIES = 4096
_MAX_ARCHIVE_SCAN_DEPTH = 32


class OpenSpecError(RuntimeError):
    """A bounded native OpenSpec operation could not be completed safely."""


def _validate_item_name(value: str) -> str:
    if not isinstance(value, str) or not _ITEM_NAME.fullmatch(value):
        raise OpenSpecError("OpenSpec item names must be lowercase kebab-case without paths or options")
    return value


def _workspace_root(workspace_id: str) -> Path:
    try:
        _, root = resolve_workspace(workspace_id)
    except WorkspaceResolutionError as exc:
        raise OpenSpecError(str(exc)) from exc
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
            raise OpenSpecError(f"OpenSpec command exceeded {timeout_seconds:g}s deadline") from exc
        if exc.kind == "output_limit":
            raise OpenSpecError(
                f"OpenSpec command exceeded the {max_output_bytes}-byte output limit"
            ) from exc
        if exc.kind == "start":
            raise OpenSpecError(f"could not start the pinned OpenSpec executable: {exc}") from exc
        raise OpenSpecError(f"OpenSpec process failed: {exc}") from exc


def _directory_identity(path: Path, label: str) -> tuple[str, int, int, int, int]:
    try:
        info = path.lstat()
    except OSError as exc:
        raise OpenSpecError(f"{label} is missing or unsafe") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise OpenSpecError(f"{label} is missing or unsafe")
    return str(path), info.st_dev, info.st_ino, info.st_nlink, 0


def _optional_directory_identity(path: Path, label: str) -> tuple[str, int, int, int, int]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return str(path), 0, 0, 0, 0
    except OSError as exc:
        raise OpenSpecError(f"{label} is unsafe") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise OpenSpecError(f"{label} is unsafe")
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
                    if entry.is_symlink():
                        raise OpenSpecError("active OpenSpec change specs/ tree contains a symlink")
                    source = Path(entry.path)
                    target = target_dir / entry.name
                    source_info = entry.stat(follow_symlinks=False)
                    try:
                        target_info = target.lstat()
                    except FileNotFoundError:
                        target_info = None
                    except OSError as exc:
                        raise OpenSpecError("OpenSpec destination spec target is unsafe") from exc

                    if entry.is_dir(follow_symlinks=False):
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
                    elif entry.is_file(follow_symlinks=False):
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


def _run(
    project_root: Path,
    workspace_id: str,
    arguments: Sequence[str],
    *,
    manifest_path: Path | None = None,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    required_change: str | None = None,
) -> ProcessResult:
    # Fingerprint the workspace and any archive merge targets on both sides
    # of binary lookup so replacement by another real directory/file is detected.
    initial_root = _workspace_root(workspace_id)
    initial_identity = _workspace_identity(initial_root, required_change=required_change)
    executable = component_install_status(
        project_root,
        "openspec",
        manifest_path=manifest_path,
    )
    if executable is None:
        raise OpenSpecError(
            "pinned OpenSpec is not installed in this MCP Lab state; "
            "run 'mcp-lab --root <MCP-Lab-root> components install openspec' first"
        )
    current_identity = _workspace_identity(initial_root, required_change=required_change)
    if current_identity != initial_identity:
        raise OpenSpecError("registered workspace or archive targets changed during binary lookup")
    return _run_native(
        executable,
        arguments,
        cwd=initial_root,
        environment=_child_environment(),
        timeout_seconds=timeout_seconds,
    )


def list_items(
    project_root: Path,
    workspace_id: str,
    *,
    specs: bool = False,
    sort: str = "recent",
    manifest_path: Path | None = None,
) -> ProcessResult:
    if sort not in {"recent", "name"}:
        raise OpenSpecError("OpenSpec sort must be recent or name")
    arguments = ["list", "--json", "--sort", sort]
    if specs:
        arguments.append("--specs")
    return _run(project_root, workspace_id, arguments, manifest_path=manifest_path)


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
    return _run(
        project_root,
        workspace_id,
        ["archive", name, "--yes"],
        manifest_path=manifest_path,
        timeout_seconds=_ARCHIVE_TIMEOUT_SECONDS,
        required_change=name,
    )
