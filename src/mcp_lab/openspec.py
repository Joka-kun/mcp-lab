"""Bounded native OpenSpec lifecycle operations for an explicitly selected workspace."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import os
from pathlib import Path
import re
import stat

from mcp_lab._process import ProcessResult, ProcessRunnerError, run_bounded_process
from mcp_lab.artifacts import component_install_status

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


def _workspace_root(value: Path) -> Path:
    try:
        return value.expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise OpenSpecError(f"OpenSpec workspace does not exist or cannot be resolved safely: {value}") from exc


def _require_real_directory(path: Path, label: str) -> None:
    try:
        mode = path.lstat().st_mode
    except OSError as exc:
        raise OpenSpecError(f"{label} is missing or unsafe") from exc
    if not stat.S_ISDIR(mode):
        raise OpenSpecError(f"{label} is missing or unsafe")


def _require_optional_real_directory(path: Path, label: str) -> None:
    """Allow a missing destination directory, but never follow a symlink."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    except OSError as exc:
        raise OpenSpecError(f"{label} is unsafe") from exc
    if not stat.S_ISDIR(mode):
        raise OpenSpecError(f"{label} is unsafe")


def _validate_archive_spec_targets(change_dir: Path, specs_root: Path) -> None:
    """Reject symlinks and incompatible existing targets before native spec merge."""
    source_specs = change_dir / "specs"
    try:
        source_mode = source_specs.lstat().st_mode
    except FileNotFoundError:
        return
    except OSError as exc:
        raise OpenSpecError("active OpenSpec change specs/ tree is unsafe") from exc
    if not stat.S_ISDIR(source_mode):
        raise OpenSpecError("active OpenSpec change specs/ tree is unsafe")

    _require_optional_real_directory(specs_root, "OpenSpec destination specs/ directory")
    pending = [(source_specs, specs_root)]
    while pending:
        source_dir, target_dir = pending.pop()
        try:
            entries = list(os.scandir(source_dir))
        except OSError as exc:
            raise OpenSpecError("active OpenSpec change specs/ tree cannot be inspected safely") from exc

        for entry in entries:
            if entry.is_symlink():
                raise OpenSpecError("active OpenSpec change specs/ tree contains a symlink")
            source = Path(entry.path)
            target = target_dir / entry.name
            try:
                target_info = target.lstat()
            except FileNotFoundError:
                target_info = None
            except OSError as exc:
                raise OpenSpecError("OpenSpec destination spec target is unsafe") from exc

            if entry.is_dir(follow_symlinks=False):
                if target_info is not None and not stat.S_ISDIR(target_info.st_mode):
                    raise OpenSpecError("OpenSpec destination spec directory is not a real directory")
                pending.append((source, target))
            elif entry.is_file(follow_symlinks=False):
                if target_info is not None and (
                    not stat.S_ISREG(target_info.st_mode) or target_info.st_nlink > 1
                ):
                    raise OpenSpecError("OpenSpec destination spec file is not a private regular file")
            else:
                raise OpenSpecError("active OpenSpec change specs/ tree contains an unsupported file")


def _revalidate_workspace_root(root: Path, *, required_change: str | None = None) -> None:
    """Reject workspace, archive and spec-target symlink replacement before native execution."""
    _require_real_directory(root, "OpenSpec workspace")
    openspec_root = root / "openspec"
    _require_real_directory(openspec_root, "workspace openspec/ directory")
    if required_change is not None:
        changes_dir = openspec_root / "changes"
        _require_real_directory(changes_dir, "OpenSpec changes directory")
        change_dir = changes_dir / required_change
        _require_real_directory(change_dir, f"active OpenSpec change {required_change}")
        _require_optional_real_directory(
            changes_dir / "archive",
            "OpenSpec changes/archive/ destination",
        )
        _validate_archive_spec_targets(change_dir, openspec_root / "specs")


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
    environment: Mapping[str, str],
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
        if exc.kind == "start":
            raise OpenSpecError(f"could not start the pinned OpenSpec executable: {exc}") from exc
        raise OpenSpecError(f"OpenSpec command {exc}") from exc


def _run(
    project_root: Path,
    workspace: Path,
    arguments: Sequence[str],
    *,
    manifest_path: Path | None = None,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    required_change: str | None = None,
) -> ProcessResult:
    root = _workspace_root(workspace)
    _revalidate_workspace_root(root, required_change=required_change)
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
    _revalidate_workspace_root(root, required_change=required_change)
    return _run_native(
        executable,
        arguments,
        cwd=root,
        environment=environment,
        timeout_seconds=timeout_seconds,
    )


def list_items(
    project_root: Path,
    workspace: Path,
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
    return _run(project_root, workspace, arguments, manifest_path=manifest_path)


def show_item(
    project_root: Path,
    workspace: Path,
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
    return _run(project_root, workspace, arguments, manifest_path=manifest_path)


def validate_item(
    project_root: Path,
    workspace: Path,
    item: str,
    *,
    manifest_path: Path | None = None,
) -> ProcessResult:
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
) -> ProcessResult:
    if not confirmed:
        raise OpenSpecError(
            "archiving merges delta specs and moves the change; review the workspace and pass --confirm"
        )
    name = _validate_item_name(change)
    return _run(
        project_root,
        workspace,
        ["archive", name, "--yes"],
        manifest_path=manifest_path,
        timeout_seconds=_ARCHIVE_TIMEOUT_SECONDS,
        required_change=name,
    )
