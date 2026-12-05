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


class OpenSpecError(RuntimeError):
    """A bounded native OpenSpec operation could not be completed safely."""


def _validate_item_name(value: str) -> str:
    if not isinstance(value, str) or not _ITEM_NAME.fullmatch(value):
        raise OpenSpecError("OpenSpec item names must be lowercase kebab-case without paths or options")
    return value


def _require_real_directory(path: Path, label: str) -> None:
    try:
        mode = path.lstat().st_mode
    except OSError as exc:
        raise OpenSpecError(f"{label} is missing or unsafe") from exc
    if not stat.S_ISDIR(mode):
        raise OpenSpecError(f"{label} is missing or unsafe")


def _workspace_root(workspace_id: str) -> Path:
    try:
        _, root = resolve_workspace(workspace_id)
    except WorkspaceResolutionError as exc:
        raise OpenSpecError(str(exc)) from exc
    _require_real_directory(root / "openspec", "workspace openspec/ directory")
    return root


def _directory_identity(path: Path, label: str) -> tuple[int, int]:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise OpenSpecError(f"{label} is missing or unsafe") from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise OpenSpecError(f"{label} is missing or unsafe")
    return metadata.st_dev, metadata.st_ino


def _optional_directory_identity(path: Path, label: str) -> tuple[int, int] | None:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise OpenSpecError(f"{label} is unsafe") from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise OpenSpecError(f"{label} is unsafe")
    return metadata.st_dev, metadata.st_ino


def _workspace_identity(
    root: Path,
    *,
    required_change: str | None = None,
) -> tuple[tuple[int, int] | None, ...]:
    openspec_dir = root / "openspec"
    changes_dir = openspec_dir / "changes"
    changes_identity = _optional_directory_identity(
        changes_dir,
        "OpenSpec changes directory",
    )
    identities: list[tuple[int, int] | None] = [
        _directory_identity(root, "OpenSpec workspace"),
        _directory_identity(openspec_dir, "workspace openspec/ directory"),
        _optional_directory_identity(openspec_dir / "specs", "OpenSpec specs directory"),
        changes_identity,
        (
            _optional_directory_identity(changes_dir / "archive", "OpenSpec archive directory")
            if changes_identity is not None
            else None
        ),
    ]
    if required_change is not None:
        if changes_identity is None:
            raise OpenSpecError("OpenSpec changes directory is missing or unsafe")
        identities.append(
            _directory_identity(
                changes_dir / required_change,
                f"active OpenSpec change {required_change}",
            )
        )
    return tuple(identities)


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
    if (
        isinstance(arguments, (str, bytes))
        or not isinstance(arguments, Sequence)
        or not arguments
        or any(not isinstance(item, str) or "\x00" in item for item in arguments)
    ):
        raise OpenSpecError("invalid native OpenSpec argument vector")
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or timeout_seconds <= 0
        or type(max_output_bytes) is not int
        or max_output_bytes <= 0
    ):
        raise OpenSpecError("OpenSpec timeout and output limits must be positive")
    try:
        result = run_bounded_process(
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

    return result


def _run(
    project_root: Path,
    workspace_id: str,
    arguments: Sequence[str],
    *,
    manifest_path: Path | None = None,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    required_change: str | None = None,
) -> ProcessResult:
    root = _workspace_root(workspace_id)
    initial_identity = _workspace_identity(root, required_change=required_change)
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
    environment = _child_environment()
    current_root = _workspace_root(workspace_id)
    current_identity = _workspace_identity(current_root, required_change=required_change)
    if current_root != root or current_identity != initial_identity:
        raise OpenSpecError(
            "registered workspace or active OpenSpec change was replaced during executable resolution"
        )
    return _run_native(
        executable,
        arguments,
        cwd=current_root,
        environment=environment,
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
    if not confirmed:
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
