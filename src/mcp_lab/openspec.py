"""Bounded native OpenSpec lifecycle operations for registered workspaces."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Sequence

from mcp_lab._process import ProcessRunnerError, run_bounded_process
from mcp_lab.artifacts import component_install_status
from mcp_lab.state import WorkspaceResolutionError, resolve_workspace

_ITEM_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_MAX_OUTPUT_BYTES = 1_000_000
_DEFAULT_TIMEOUT_SECONDS = 30
_ARCHIVE_TIMEOUT_SECONDS = 120


class OpenSpecError(RuntimeError):
    """A bounded native OpenSpec operation could not be completed safely."""


@dataclass(frozen=True, slots=True)
class OpenSpecResult:
    returncode: int
    stdout: str
    stderr: str


def _validate_item_name(value: str) -> str:
    if not isinstance(value, str) or not _ITEM_NAME.fullmatch(value):
        raise OpenSpecError("OpenSpec item names must be lowercase kebab-case without paths or options")
    return value


def _workspace_root(workspace_id: str) -> Path:
    try:
        _, root = resolve_workspace(workspace_id)
    except WorkspaceResolutionError as exc:
        raise OpenSpecError(str(exc)) from exc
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
    if not arguments or any(not isinstance(item, str) or "\x00" in item for item in arguments):
        raise OpenSpecError("invalid native OpenSpec argument vector")
    if timeout_seconds <= 0 or max_output_bytes <= 0:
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

    return OpenSpecResult(result.returncode, result.stdout, result.stderr)


def _run(
    project_root: Path,
    workspace_id: str,
    arguments: Sequence[str],
    *,
    manifest_path: Path | None = None,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
) -> OpenSpecResult:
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
    # Resolve after binary verification so the selected root is checked as close
    # as possible to process creation; archive_change also checks its target first.
    root = _workspace_root(workspace_id)
    return _run_native(
        executable,
        arguments,
        cwd=root,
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
) -> OpenSpecResult:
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
) -> OpenSpecResult:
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
) -> OpenSpecResult:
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
) -> OpenSpecResult:
    if not confirmed:
        raise OpenSpecError(
            "archiving merges delta specs and moves the change; review the workspace and pass --confirm"
        )
    name = _validate_item_name(change)
    root = _workspace_root(workspace_id)
    changes_dir = root / "openspec" / "changes"
    if changes_dir.is_symlink() or not changes_dir.is_dir():
        raise OpenSpecError("OpenSpec changes directory is missing or unsafe")
    change_dir = changes_dir / name
    if change_dir.is_symlink() or not change_dir.is_dir():
        raise OpenSpecError(f"active OpenSpec change does not exist: {name}")
    return _run(
        project_root,
        workspace_id,
        ["archive", name, "--yes"],
        manifest_path=manifest_path,
        timeout_seconds=_ARCHIVE_TIMEOUT_SECONDS,
    )
