"""Registry and validation for explicitly registered Compose projects.

A Compose project is registered by its canonical root and a validated file set.
Registration resolves the root, rejects traversal and symlink escapes, rejects
Compose ``include`` directives that reach outside the root, and never accepts an
arbitrary unregistered path. Stored projects are the only Compose roots the
control plane may operate on; the effective configuration and lifecycle live in
the Compose adapter slice.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from mcp_lab._process import ProcessRunnerError, run_bounded_process
from mcp_lab.infrastructure_executor import local_process_environment
from mcp_lab.infrastructure_operations import InfrastructureOperationError, operation_definition
from mcp_lab.infrastructure_state import InfrastructureTarget
from mcp_lab.state import _database, _validate_name

_MAX_FILES = 64
_MAX_INCLUDE_TEXT = 512 * 1024


class ComposeProjectError(ValueError):
    """A Compose project root, file set or include is invalid or unregistered."""


@dataclass(frozen=True, slots=True)
class ComposeProject:
    id: str
    name: str
    root: str
    files: tuple[str, ...]
    created_at: str
    updated_at: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _project(row: sqlite3.Row) -> ComposeProject:
    try:
        files = json.loads(row["files_json"])
    except (TypeError, ValueError) as exc:
        raise ComposeProjectError("stored compose project files are invalid") from exc
    if not isinstance(files, list) or any(not isinstance(item, str) for item in files):
        raise ComposeProjectError("stored compose project files are invalid")
    return ComposeProject(
        id=row["id"],
        name=row["name"],
        root=row["root_path"],
        files=tuple(files),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _canonical_root(root: str | Path) -> Path:
    candidate = Path(root).expanduser()
    if not candidate.is_absolute():
        raise ComposeProjectError("compose project root must be an absolute path")
    try:
        canonical = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ComposeProjectError("compose project root must exist and resolve safely") from exc
    if not canonical.is_dir():
        raise ComposeProjectError("compose project root must be an existing directory")
    return canonical


def _validate_files(root: Path, files: Any) -> tuple[str, ...]:
    if not isinstance(files, (list, tuple)) or not files:
        raise ComposeProjectError("a compose project needs at least one file")
    if len(files) > _MAX_FILES:
        raise ComposeProjectError(f"a compose project accepts at most {_MAX_FILES} files")
    validated: list[str] = []
    for entry in files:
        if not isinstance(entry, str) or not entry.strip():
            raise ComposeProjectError("compose file entries must be non-empty strings")
        relative = Path(entry.strip())
        if relative.is_absolute():
            raise ComposeProjectError("compose files must be relative to the project root")
        if any(part == ".." for part in relative.parts):
            raise ComposeProjectError(f"compose file {entry!r} traverses outside the project root")
        candidate = root / relative
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ComposeProjectError(f"compose file {entry!r} does not exist under the root") from exc
        if not resolved.is_relative_to(root):
            raise ComposeProjectError(f"compose file {entry!r} resolves outside the project root")
        if not resolved.is_file():
            raise ComposeProjectError(f"compose file {entry!r} is not a regular file")
        normalized = relative.as_posix()
        if normalized not in validated:
            validated.append(normalized)
    return tuple(validated)


def _iter_include_paths(text: str) -> Iterator[str]:
    """Yield path references from top-level Compose ``include:`` blocks.

    A targeted scan covers the standard include shapes (``- path`` and
    ``- path: value``) without a full YAML parser; the block ends at the next
    top-level key.
    """
    in_include = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_include = stripped == "include:"
            continue
        if not in_include:
            continue
        if stripped.startswith("- "):
            item = stripped[2:].strip()
            if item.startswith("path:"):
                yield item[len("path:"):].strip().strip("'\"")
            elif ":" not in item and not item.startswith("{"):
                yield item.strip("'\"")


def _validate_includes(root: Path, files: tuple[str, ...]) -> None:
    for entry in files:
        path = root / entry
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ComposeProjectError(f"compose file {entry!r} could not be read") from exc
        if len(text) > _MAX_INCLUDE_TEXT:
            text = text[:_MAX_INCLUDE_TEXT]
        for included in _iter_include_paths(text):
            if not included:
                continue
            reference = Path(included)
            candidate = reference if reference.is_absolute() else root / reference
            try:
                resolved = candidate.resolve(strict=False)
            except (OSError, RuntimeError):
                resolved = candidate
            if not resolved.is_relative_to(root):
                raise ComposeProjectError(
                    f"compose file {entry!r} includes {included!r} outside the project root"
                )


def register_compose_project(name: str, root: str | Path, files: list[str] | tuple[str, ...]) -> ComposeProject:
    """Register one canonical Compose project root with a validated file set."""
    name, name_key = _validate_name(name)
    canonical_root = _canonical_root(root)
    validated_files = _validate_files(canonical_root, files)
    _validate_includes(canonical_root, validated_files)
    now = _now()
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT id FROM compose_projects WHERE name_key = ?", (name_key,)
        ).fetchone()
        if existing is not None:
            connection.rollback()
            raise ComposeProjectError("compose project is already registered")
        project_id = str(uuid.uuid4())
        connection.execute(
            """INSERT INTO compose_projects
                   (id, name, name_key, root_path, files_json, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                project_id,
                name,
                name_key,
                str(canonical_root),
                json.dumps(list(validated_files)),
                now,
                now,
            ),
        )
        connection.commit()
    project = get_compose_project(project_id)
    if project is None:
        raise ComposeProjectError("compose project could not be stored")
    return project


def list_compose_projects() -> list[ComposeProject]:
    with _database() as connection:
        rows = connection.execute(
            "SELECT * FROM compose_projects ORDER BY name COLLATE NOCASE, id"
        ).fetchall()
    return [_project(row) for row in rows]


def get_compose_project(project_id: str) -> ComposeProject | None:
    if not isinstance(project_id, str) or not project_id.strip():
        raise ComposeProjectError("compose project ID must be a non-empty string")
    with _database() as connection:
        row = connection.execute(
            "SELECT * FROM compose_projects WHERE id = ?", (project_id.strip(),)
        ).fetchone()
    return _project(row) if row is not None else None


def resolve_compose_project(project_id: str) -> tuple[ComposeProject, Path]:
    project = get_compose_project(project_id)
    if project is None:
        raise ComposeProjectError("compose project is not registered")
    return project, Path(project.root)


def resolve_compose_path(path: str | Path) -> ComposeProject:
    """Map a filesystem path to its registered project; reject arbitrary paths.

    Only a path inside a registered canonical root resolves; an unregistered or
    arbitrary path is rejected without opening or executing any file.
    """
    candidate = Path(path)
    try:
        canonical = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        canonical = candidate.absolute()
    for project in list_compose_projects():
        root = Path(project.root)
        if canonical.is_relative_to(root):
            return project
    raise ComposeProjectError("path does not belong to a registered compose project")


def _parse_compose_config(stdout: str) -> dict[str, Any]:
    return {"config": stdout}


def _compose_record_fields(record: dict[str, Any]) -> dict[str, str]:
    def pick(*names: str) -> str:
        for name in names:
            value = record.get(name)
            if isinstance(value, str):
                return value[:256]
        return ""

    return {
        "service": pick("Service", "service"),
        "name": pick("Name", "name"),
        "state": pick("State", "state", "Status"),
        "health": pick("Health", "health"),
    }


def _parse_compose_ps(stdout: str) -> dict[str, Any]:
    text = stdout.strip()
    services: list[dict[str, str]] = []
    if text:
        records: list[Any] = []
        try:
            parsed = json.loads(text)
            records = parsed if isinstance(parsed, list) else [parsed]
        except ValueError:
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except ValueError:
                    continue
        for record in records:
            if isinstance(record, dict):
                services.append(_compose_record_fields(record))
    return {"services": services, "service_count": len(services)}


_COMPOSE_PARSERS: dict[str, Any] = {
    "compose.config": _parse_compose_config,
    "compose.ps": _parse_compose_ps,
}


class ComposeAdapter:
    """Provider adapter that runs registered Compose projects through Docker.

    The adapter resolves the registered project, builds a fixed
    ``docker compose -f <file> ...`` argv for the named lifecycle, config,
    status or image-refresh operation and runs it under the shared bounded
    process runner with the project root as the working directory. Caller
    input never becomes a shell command.
    """

    provider = "compose"

    def __init__(self, *, executable: str | None = None, runner: Any = None) -> None:
        self._executable = executable
        self._runner = runner if runner is not None else run_bounded_process

    @staticmethod
    @staticmethod
    def _require_local(target: InfrastructureTarget | None) -> None:
        # Compose runs ``docker compose`` against the registered project root
        # on the local Docker engine. An ssh target would silently execute on
        # the control-plane host instead of the target, so refuse loudly.
        if target is not None and target.endpoint != "local":
            raise ComposeProjectError(
                "compose operations execute on the local Docker engine; "
                "a remote compose target is not supported"
            )
    def _resolve_executable(self) -> str:
        if self._executable:
            return self._executable
        resolved = shutil.which("docker")
        if not resolved:
            raise InfrastructureOperationError("docker executable is not available for compose")
        return resolved

    def _argv(self, project: ComposeProject, operation_id: str, arguments: dict[str, Any]) -> list[str]:
        base = operation_definition(operation_id).build_argv(arguments)
        argv = [base[0]]
        for file in project.files:
            argv += ["-f", file]
        argv += base[1:]
        return argv

    def _run(self, project: ComposeProject, argv: list[str], operation_id: str) -> Any:
        definition = operation_definition(operation_id)
        try:
            return self._runner(
                [self._resolve_executable(), *argv],
                cwd=Path(project.root),
                environment=local_process_environment(),
                timeout_seconds=definition.timeout_seconds,
                max_total_output_bytes=definition.max_output_bytes,
            )
        except ProcessRunnerError as exc:
            raise ComposeProjectError(f"{operation_id} failed ({exc.kind}): {exc}") from exc

    def execute(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self._require_local(target)
        project = get_compose_project(str(arguments.get("project", "")))
        if project is None:
            raise ComposeProjectError("compose project is not registered")
        result = self._run(project, self._argv(project, operation_id, arguments), operation_id)
        if result.returncode != 0:
            raise ComposeProjectError(f"{operation_id} failed: {result.stderr.strip()[:256]}")
        parser = _COMPOSE_PARSERS.get(operation_id)
        parsed = parser(result.stdout) if parser is not None else {"ok": True}
        parsed["operation_id"] = operation_id
        return parsed

    def reconcile(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        get_compose_project(str(arguments.get("project", "")))
        return {"effect_observed": None, "operation_id": operation_id}

    def snapshot(self, target: InfrastructureTarget, project_id: str) -> dict[str, Any]:
        """Return the bounded effective configuration as a recovery artifact."""
        self._require_local(target)
        project = get_compose_project(project_id)
        if project is None:
            raise ComposeProjectError("compose project is not registered")
        argv = self._argv(project, "compose.config", {"project": project_id})
        result = self._run(project, argv, "compose.config")
        if result.returncode != 0:
            raise ComposeProjectError(f"compose config snapshot failed: {result.stderr.strip()[:256]}")
        return {"project": project_id, "config": result.stdout}