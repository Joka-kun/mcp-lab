"""Bounded native OpenSpec lifecycle operations for an explicitly selected workspace."""
from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Sequence

from mcp_lab.artifacts import component_install_status
from mcp_lab._process import ProcessResult, ProcessRunnerError, run_bounded_process

_ITEM_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_MAX_OUTPUT_BYTES = 1_000_000
_DEFAULT_TIMEOUT_SECONDS = 30
_ARCHIVE_TIMEOUT_SECONDS = 120


class OpenSpecError(RuntimeError):
    """A bounded native OpenSpec operation could not be completed safely."""


OpenSpecResult = ProcessResult


def _validate_item_name(value: str) -> str:
    if not isinstance(value, str) or not _ITEM_NAME.fullmatch(value):
        raise OpenSpecError(
            "OpenSpec item names must be lowercase kebab-case without paths or options"
        )
    return value


def _workspace_root(value: Path) -> Path:
    try:
        root = value.expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise OpenSpecError(
            f"OpenSpec workspace does not exist or cannot be resolved safely: {value}"
        ) from exc
    if not root.is_dir():
        raise OpenSpecError(f"OpenSpec workspace is not a directory: {root}")
    openspec_dir = root / "openspec"
    if openspec_dir.is_symlink() or not openspec_dir.is_dir():
        raise OpenSpecError(f"workspace has no safe openspec/ directory: {root}")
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
) -> OpenSpecResult:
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
    ):
        raise OpenSpecError("OpenSpec timeout must be positive")
    if type(max_output_bytes) is not int or max_output_bytes <= 0:
        raise OpenSpecError("OpenSpec output limit must be a positive integer")
    try:
        return run_bounded_process(
            [str(executable), *arguments],
            cwd=cwd,
            environment=environment,
            timeout_seconds=timeout_seconds,
            max_total_output_bytes=max_output_bytes,
            max_stream_output_bytes=max_output_bytes,
        )
    except ProcessRunnerError as exc:
        if exc.kind == "timeout":
            raise OpenSpecError(
                f"OpenSpec command exceeded {timeout_seconds:g}s deadline"
            ) from exc
        if exc.kind == "start":
            raise OpenSpecError(f"OpenSpec executable could not start: {exc}") from exc
        raise OpenSpecError(f"OpenSpec command {exc}") from exc


def _run(
    project_root: Path,
    workspace: Path,
    arguments: Sequence[str],
    *,
    manifest_path: Path | None = None,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
) -> OpenSpecResult:
    root = _workspace_root(workspace)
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
    return _run_native(
        executable,
        arguments,
        cwd=root,
        environment=_child_environment(),
        timeout_seconds=timeout_seconds,
    )


def list_items(
    project_root: Path,
    workspace: Path,
    *,
    specs: bool = False,
    sort: str = "recent",
    manifest_path: Path | None = None,
) -> OpenSpecResult:
    if sort not in {"recent", "name"}:
        raise OpenSpecError("OpenSpec sort must be recent or name")
    arguments = ["list", "--json", "--sort", sort]
    if specs:
        arguments.append("--specs")
    return _run(project_root, workspace, arguments, manifest_path=manifest_path)


def show_item(
    project_root: Path,
    workspace: Path,
    item: str,
    *,
    item_type: str | None = None,
    manifest_path: Path | None = None,
) -> OpenSpecResult:
    name = _validate_item_name(item)
    if item_type not in {None, "change", "spec"}:
        raise OpenSpecError("OpenSpec type must be change or spec")
    arguments = ["show", name, "--json", "--no-interactive"]
    if item_type:
        arguments.extend(["--type", item_type])
    return _run(project_root, workspace, arguments, manifest_path=manifest_path)


def validate_item(
    project_root: Path,
    workspace: Path,
    item: str,
    *,
    manifest_path: Path | None = None,
) -> OpenSpecResult:
    name = _validate_item_name(item)
    return _run(
        project_root,
        workspace,
        ["validate", name, "--strict", "--json", "--no-interactive"],
        manifest_path=manifest_path,
    )


def archive_change(
    project_root: Path,
    workspace: Path,
    change: str,
    *,
    confirmed: bool,
    manifest_path: Path | None = None,
) -> OpenSpecResult:
    if not confirmed:
        raise OpenSpecError(
            "archiving merges delta specs and moves the change; "
            "review the workspace and pass --confirm"
        )
    name = _validate_item_name(change)
    root = _workspace_root(workspace)
    changes_dir = root / "openspec" / "changes"
    if changes_dir.is_symlink() or not changes_dir.is_dir():
        raise OpenSpecError("OpenSpec changes directory is missing or unsafe")
    change_dir = changes_dir / name
    if change_dir.is_symlink() or not change_dir.is_dir():
        raise OpenSpecError(f"active OpenSpec change does not exist: {name}")
    return _run(
        project_root,
        root,
        ["archive", name, "--yes"],
        manifest_path=manifest_path,
        timeout_seconds=_ARCHIVE_TIMEOUT_SECONDS,
    )
