"""MCP Lab-owned local state and explicit workspace registry.

The registry stores metadata only. It never scans directories or reads project files.
"""
from __future__ import annotations

import fcntl
import functools
import os
import shutil
import sqlite3
import stat
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

_STATE_ENV = "MCP_LAB_STATE_DIR"
_DATABASE_NAME = "state.sqlite3"
_SCHEMA_VERSION = 12
_MAX_WORKSPACE_NAME = 80
WORKFLOW_SCRATCH = "workflow-scratch"
_ANY_COMPONENT_STATE = object()


@dataclass(frozen=True, slots=True)
class Workspace:
    id: str
    name: str
    path: str
    created_at: str


@dataclass(frozen=True, slots=True)
class WorkspaceUnregisterPreview:
    id: str
    found: bool
    name: str | None = None
    path: str | None = None
    path_available: bool | None = None
    project_references: int = 0
    queued_workflows: int = 0
    running_workflows: int = 0
    awaiting_candidate_workflows: int = 0
    can_unregister: bool = False


class WorkspaceDependencyError(ValueError):
    """Raised when live MCP Lab records still depend on a workspace."""

    def __init__(self, preview: WorkspaceUnregisterPreview):
        self.preview = preview
        blockers = []
        if preview.project_references:
            blockers.append(f"projects={preview.project_references}")
        if preview.queued_workflows:
            blockers.append(f"queued_workflows={preview.queued_workflows}")
        if preview.running_workflows:
            blockers.append(f"running_workflows={preview.running_workflows}")
        if preview.awaiting_candidate_workflows:
            blockers.append(f"awaiting_candidate_workflows={preview.awaiting_candidate_workflows}")
        super().__init__("workspace has active dependencies: " + ", ".join(blockers))


class WorkspaceResolutionError(ValueError):
    """A registered workspace is missing or no longer matches its canonical path."""


class StateRestorePending(ValueError):
    """A previous restore has not finished and requires operator recovery."""


def _restore_intent_path(state: Path) -> Path:
    # This file must survive moving or replacing the registry directory.
    return state.with_name(state.name + ".restore-pending")


def _require_finished_restore(state: Path) -> None:
    try:
        _restore_intent_path(state).lstat()
    except FileNotFoundError:
        return
    raise StateRestorePending("registry restore is incomplete; see BACKUP_RESTORE.md before reopening state")


def default_state_dir() -> Path:
    """Return the standalone MCP Lab state directory without consulting other services."""
    configured = os.environ.get(_STATE_ENV)
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise ValueError(f"{_STATE_ENV} must be an absolute path")
        return path

    xdg_state_home = os.environ.get("XDG_STATE_HOME")
    if xdg_state_home:
        root = Path(xdg_state_home).expanduser()
        if not root.is_absolute():
            raise ValueError("XDG_STATE_HOME must be an absolute path")
    else:
        root = Path.home() / ".local" / "state"
    legacy = root / "mcp-lab"
    configured_root = os.environ.get("MCP_LAB_ROOT")
    checkout = Path(configured_root).expanduser().resolve() if configured_root else Path.cwd()
    if configured_root or (
        (checkout / "compose.yaml").is_file()
        and (checkout / "versions" / "components.lock.json").is_file()
    ):
        local = checkout / ".state" / "registry"
        # Preserve existing state until the operator explicitly relocates it.
        # Keep the selected registry stable even while restore has renamed it.
        local_lock = local.with_name(local.name + ".maintenance.lock")
        if (local.exists() or os.path.lexists(local_lock) or os.path.lexists(_restore_intent_path(local))
                or not (legacy / _DATABASE_NAME).exists()):
            return local
    return legacy


def _assert_owned_private(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    expected_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not expected_type:
        raise PermissionError(f"MCP Lab state path has an unsafe file type: {path.name}")

    getuid = getattr(os, "getuid", None)
    if getuid is not None and info.st_uid != getuid():
        raise PermissionError(f"MCP Lab state path is not owned by the current user: {path.name}")

    if stat.S_IMODE(info.st_mode) & 0o077:
        raise PermissionError(f"MCP Lab state path must be owner-only (mode 0700/0600): {path.name}")


def _ensure_private_state_dir(state_dir: Path) -> Path:
    """Create and verify the registry only after taking its maintenance lock."""
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if state_dir.is_symlink():
        raise PermissionError("MCP Lab state directory must not be a symbolic link")

    state_dir = state_dir.resolve(strict=True)
    _assert_owned_private(state_dir, directory=True)
    return state_dir



def private_state_dir() -> Path:
    """Resolve the owner-only registry without racing a restore rename."""
    with maintenance_lock() as state_dir:
        return state_dir


def remove_workflow_scratch(path: Path) -> None:
    if path.exists() or path.is_symlink():
        _assert_owned_private(path, directory=True)
        shutil.rmtree(path)


_BUSY_MESSAGE = "MCP Lab state is busy with maintenance or active operations"


class StateBusy(RuntimeError):
    """The registry is held by another process's exclusive maintenance operation.

    A backup, restore or store migration legitimately holds the barrier for a
    while, so callers that poll the state -- the Core worker loop and the MCP
    tools -- retry instead of treating this as a fatal error.
    """


_LOCK_NESTING = threading.local()


@contextmanager
def maintenance_lock(
    *, exclusive: bool = False, timeout: float | None = None, create: bool = True,
) -> Iterator[Path]:
    """Coordinate state operations across local processes.

    Cross-process coordination stays a real non-blocking flock. A nested
    shared request on the same thread is served from the per-thread hold
    registry instead: the thread already holds at least shared strength, and
    a second flock on another descriptor would self-conflict with the
    existing hold (for example, the exclusive backup barrier around a state
    read). An exclusive request always takes the real path.

    When another process holds the barrier, a request raises ``StateBusy``:
    that is a retryable condition, not a lost operation.
    A non-provisioning reader uses create=False; missing state is not repaired.
    """
    configured = default_state_dir()
    if create:
        configured.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    state = configured.parent.resolve(strict=True) / configured.name
    # The lock must survive replacement of the registry directory itself.
    path = state.with_name(state.name + ".maintenance.lock")
    canonical = str(path)
    holds = getattr(_LOCK_NESTING, "holds", None)
    if holds is None:
        holds = {}
        _LOCK_NESTING.holds = holds
    if not exclusive and holds.get(canonical):
        _require_finished_restore(state)
        holds[canonical] += 1
        try:
            yield state
        finally:
            holds[canonical] -= 1
        return
    flags = (os.O_CREAT if create else 0) | (os.O_RDWR if create or exclusive else os.O_RDONLY)
    descriptor = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise PermissionError("maintenance lock must be an owner-only regular file")
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        if timeout is None:
            try:
                fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise StateBusy(_BUSY_MESSAGE) from exc
        else:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise StateBusy(_BUSY_MESSAGE)
                    time.sleep(0.05)
        # Another process may have died after taking the exclusive lock. Check
        # its durable intent before creating or trusting either registry revision.
        _require_finished_restore(state)
        if create:
            state = _ensure_private_state_dir(state)
        else:
            _assert_owned_private(state, directory=True)
        holds[canonical] = holds.get(canonical, 0) + 1
        try:
            yield state
        finally:
            holds[canonical] -= 1
    finally:
        os.close(descriptor)


def guarded_operation(function):
    """Hold the shared maintenance barrier for an entire multi-step operation."""
    @functools.wraps(function)
    def wrapped(*args, **kwargs):
        with maintenance_lock():
            return function(*args, **kwargs)
    return wrapped


def _database_path() -> Path:
    state_dir = private_state_dir()

    database = state_dir / _DATABASE_NAME
    try:
        descriptor = os.open(database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(descriptor)

    if database.is_symlink():
        raise PermissionError("MCP Lab state database must not be a symbolic link")
    _assert_owned_private(database, directory=False)
    return database


def _open_database() -> sqlite3.Connection:
    connection = sqlite3.connect(_database_path(), timeout=5.0, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA synchronous = FULL")

    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if 0 <= version < _SCHEMA_VERSION:
        connection.execute("BEGIN IMMEDIATE")
        try:
            # Re-read after acquiring the write lock: another process may have
            # initialized the database while this connection was waiting.
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version == 0:
                connection.execute(
                    """
                    CREATE TABLE workspaces (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        name_key TEXT NOT NULL UNIQUE,
                        root_path TEXT NOT NULL UNIQUE,
                        created_at TEXT NOT NULL
                    )
                    """
                )
            if version in (0, 1):
                connection.execute(
                    """
                    CREATE TABLE projects (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        workspace_id TEXT UNIQUE REFERENCES workspaces(id),
                        repository TEXT UNIQUE,
                        remote TEXT,
                        CHECK (workspace_id IS NOT NULL OR repository IS NOT NULL),
                        CHECK ((remote IS NOT NULL) = (workspace_id IS NOT NULL AND repository IS NOT NULL))
                    )
                    """
                )
            if version in (0, 1, 2):
                connection.execute(
                    """CREATE TABLE workflow_runs (
                        id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL
                    )"""
                )
                connection.execute(
                    """CREATE TABLE workflow_events (
                        sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES workflow_runs(id),
                        status TEXT NOT NULL, attempt_id TEXT, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )"""
                )
            if 0 <= version < 4:
                connection.execute("DROP INDEX IF EXISTS workflow_ready")
                connection.execute(
                    """CREATE INDEX workflow_ready ON workflow_runs(status)
                       WHERE status IN ('queued', 'running')
                         AND json_type(payload, '$.worker_image') = 'text'"""
                )
                connection.execute(
                    """CREATE UNIQUE INDEX workflow_request_key ON workflow_runs(
                           json_extract(payload, '$.workspace_id'),
                           json_extract(payload, '$.request_key')
                       ) WHERE json_type(payload, '$.request_key') = 'text'"""
                )
                connection.execute("PRAGMA user_version = 4")
                version = 4
            if 0 <= version < 5:
                connection.execute(
                    """CREATE TABLE component_activations (
                        root_path TEXT NOT NULL,
                        component_id TEXT NOT NULL,
                        active_version TEXT NOT NULL,
                        active_artifact_sha256 TEXT NOT NULL,
                        previous_version TEXT,
                        previous_artifact_sha256 TEXT,
                        activated_at TEXT NOT NULL,
                        PRIMARY KEY (root_path, component_id),
                        CHECK (length(active_artifact_sha256) = 64),
                        CHECK (previous_artifact_sha256 IS NULL OR length(previous_artifact_sha256) = 64)
                    )"""
                )
                connection.execute("PRAGMA user_version = 5")
                version = 5
            if 0 <= version < 6:
                connection.execute(
                    """CREATE TABLE infrastructure_targets (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        name_key TEXT NOT NULL UNIQUE,
                        provider TEXT NOT NULL,
                        endpoint TEXT NOT NULL,
                        host_key_sha256 TEXT,
                        credential_ref TEXT,
                        privilege_level TEXT NOT NULL DEFAULT 'unknown'
                            CHECK (privilege_level IN ('unknown', 'rootless', 'host-admin-equivalent')),
                        enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                        capabilities_json TEXT NOT NULL DEFAULT '[]',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        CHECK (host_key_sha256 IS NULL OR length(host_key_sha256) = 64)
                    )"""
                )
                connection.execute(
                    """CREATE TABLE infrastructure_plans (
                        id TEXT PRIMARY KEY,
                        target_id TEXT NOT NULL REFERENCES infrastructure_targets(id),
                        operation_id TEXT NOT NULL,
                        arguments_json TEXT NOT NULL,
                        arguments_sha256 TEXT NOT NULL CHECK (length(arguments_sha256) = 64),
                        risk TEXT NOT NULL CHECK (risk IN ('read-only', 'change', 'destructive', 'critical')),
                        status TEXT NOT NULL CHECK (status IN ('planned', 'confirmed', 'running', 'completed', 'failed', 'cancelled', 'interrupted', 'expired')),
                        confirmation_sha256 TEXT,
                        idempotency_key TEXT NOT NULL,
                        recovery_json TEXT,
                        expires_at TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE (target_id, idempotency_key),
                        CHECK (confirmation_sha256 IS NULL OR length(confirmation_sha256) = 64)
                    )"""
                )
                connection.execute(
                    """CREATE TABLE infrastructure_runs (
                        id TEXT PRIMARY KEY,
                        plan_id TEXT NOT NULL REFERENCES infrastructure_plans(id),
                        attempt INTEGER NOT NULL CHECK (attempt > 0),
                        status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed', 'cancelled', 'interrupted', 'reconciled')),
                        started_at TEXT NOT NULL,
                        completed_at TEXT,
                        result_json TEXT,
                        error_code TEXT,
                        UNIQUE (plan_id, attempt)
                    )"""
                )
                connection.execute(
                    """CREATE TABLE infrastructure_leases (
                        target_id TEXT NOT NULL REFERENCES infrastructure_targets(id),
                        resource_key TEXT NOT NULL,
                        run_id TEXT NOT NULL REFERENCES infrastructure_runs(id),
                        expires_at TEXT NOT NULL,
                        PRIMARY KEY (target_id, resource_key)
                    )"""
                )
                connection.execute(
                    """CREATE TABLE infrastructure_events (
                        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                        plan_id TEXT NOT NULL REFERENCES infrastructure_plans(id),
                        run_id TEXT REFERENCES infrastructure_runs(id),
                        actor TEXT NOT NULL,
                        channel TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        details_json TEXT NOT NULL,
                        recorded_at TEXT NOT NULL
                    )"""
                )
                connection.execute(
                    "CREATE INDEX infrastructure_plans_target_status ON infrastructure_plans(target_id, status, expires_at)"
                )
                connection.execute("CREATE INDEX infrastructure_runs_plan ON infrastructure_runs(plan_id, attempt)")
                connection.execute("CREATE INDEX infrastructure_events_plan ON infrastructure_events(plan_id, sequence)")
                connection.execute(
                    """CREATE TRIGGER infrastructure_events_no_update
                       BEFORE UPDATE ON infrastructure_events
                       BEGIN SELECT RAISE(ABORT, 'infrastructure audit events are append-only'); END"""
                )
                connection.execute(
                    """CREATE TRIGGER infrastructure_events_no_delete
                       BEFORE DELETE ON infrastructure_events
                       BEGIN SELECT RAISE(ABORT, 'infrastructure audit events are append-only'); END"""
                )
                connection.execute("PRAGMA user_version = 6")
                version = 6
            if 0 <= version < 7:
                connection.execute(
                    """ALTER TABLE infrastructure_targets
                       ADD COLUMN allowed_operations_json TEXT NOT NULL DEFAULT '[]'"""
                )
                connection.execute(
                    """ALTER TABLE infrastructure_targets
                       ADD COLUMN rootful_accepted INTEGER NOT NULL DEFAULT 0
                           CHECK (rootful_accepted IN (0, 1))"""
                )
                connection.execute(
                    """ALTER TABLE infrastructure_plans
                       ADD COLUMN resource_key TEXT NOT NULL DEFAULT '*'"""
                )
                connection.execute("PRAGMA user_version = 7")
                version = 7
            if 0 <= version < 8:
                connection.execute(
                    """CREATE TABLE compose_projects (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        name_key TEXT NOT NULL UNIQUE,
                        root_path TEXT NOT NULL,
                        files_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )"""
                )
                connection.execute("PRAGMA user_version = 8")
                version = 8
            if version == 8:
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS workspace_bindings (
                        workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
                        git_anchor TEXT,
                        private_specs INTEGER NOT NULL DEFAULT 0 CHECK (private_specs IN (0, 1))
                    )"""
                )
                connection.execute("PRAGMA user_version = 9")
                version = 9
            if 0 <= version < 10:
                # dev_queue and unregister-preview scan workflow_runs by
                # workspace and join workflow_events by run_id; both were
                # full scans. These additive indexes turn them into seeks.
                def _has_table(name: str) -> bool:
                    return connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,),
                    ).fetchone() is not None
                if _has_table("workflow_runs"):
                    connection.execute(
                        """CREATE INDEX IF NOT EXISTS workflow_runs_workspace ON workflow_runs(
                               json_extract(payload, '$.workspace_id')
                           ) WHERE json_extract(payload, '$.workspace_id') IS NOT NULL"""
                    )
                if _has_table("workflow_events"):
                    connection.execute(
                        "CREATE INDEX IF NOT EXISTS workflow_events_run ON workflow_events(run_id, sequence)"
                    )
                connection.execute("PRAGMA user_version = 10")
                version = 10
            if 0 <= version < 11:
                # Candidate queue cursors probe verified events by run_id.
                # A partial run_id index avoids scanning every event for a run.
                if _has_table("workflow_events"):
                    connection.execute(
                        "CREATE INDEX IF NOT EXISTS workflow_events_verified_run "
                        "ON workflow_events(run_id) WHERE status='verified'"
                    )
                connection.execute("PRAGMA user_version = 11")
                version = 11
            if 0 <= version < 12:
                # Replace the earlier status-only index from schema v11. It
                # could not seek by run_id in the correlated candidate query.
                if _has_table("workflow_events"):
                    connection.execute("DROP INDEX IF EXISTS workflow_events_verified")
                    connection.execute(
                        "CREATE INDEX IF NOT EXISTS workflow_events_verified_run "
                        "ON workflow_events(run_id) WHERE status='verified'"
                    )
                connection.execute("PRAGMA user_version = 12")
                version = 12
            connection.commit()
        except Exception:
            connection.rollback()
            connection.close()
            raise

    if version != _SCHEMA_VERSION:
        connection.close()
        raise RuntimeError(
            f"unsupported MCP Lab state schema version {version}; "
            f"this build supports {_SCHEMA_VERSION}"
        )
    return connection


@contextmanager
def _database() -> Iterator[sqlite3.Connection]:
    with maintenance_lock():
        connection = _open_database()
        try:
            yield connection
        finally:
            connection.close()


@contextmanager
def _read_database(state: Path) -> Iterator[sqlite3.Connection | None]:
    """Read an existing registry while the caller holds its maintenance lock."""
    database = state / _DATABASE_NAME
    try:
        _assert_owned_private(database, directory=False)
    except FileNotFoundError:
        yield None
        return
    # MCP Lab's registry uses a rollback journal. A read-only SQLite connection
    # can still create -wal/-shm if the registry was externally switched to WAL.
    with database.open("rb") as source:
        if 2 in source.read(20)[18:20]:  # SQLite file format write/read versions
            raise ValueError("read-only workflow lookup requires a rollback-journal registry")
    connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5.0, isolation_level=None)
    try:
        connection.row_factory = sqlite3.Row
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version != _SCHEMA_VERSION:
            raise ValueError(f"unsupported MCP Lab state schema version {version}; this build supports {_SCHEMA_VERSION}")
        yield connection
    finally:
        connection.close()


def _validate_name(name: str) -> tuple[str, str]:
    if not isinstance(name, str):
        raise ValueError("workspace name must be a string")
    normalized = unicodedata.normalize("NFC", name.strip())
    if not normalized or len(normalized) > _MAX_WORKSPACE_NAME:
        raise ValueError(f"workspace name must contain 1-{_MAX_WORKSPACE_NAME} characters")
    if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
        raise ValueError("workspace name must not contain control characters")
    return normalized, normalized.casefold()


def _canonical_workspace_path(path: str | Path) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        raise ValueError("workspace path must be absolute")
    try:
        canonical = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("workspace path must exist and resolve safely") from exc
    if not canonical.is_dir():
        raise ValueError("workspace path must be an existing directory")
    if canonical == Path(canonical.anchor):
        raise ValueError("filesystem root cannot be registered as a workspace")
    return canonical


def _from_row(row: sqlite3.Row) -> Workspace:
    return Workspace(
        id=row["id"],
        name=row["name"],
        path=row["root_path"],
        created_at=row["created_at"],
    )


def get_workspace(workspace_id: str) -> Workspace | None:
    """Return one explicitly registered workspace by its stable ID."""
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise ValueError("workspace ID must be a non-empty string")
    with _database() as connection:
        row = connection.execute(
            """
            SELECT id, name, root_path, created_at
            FROM workspaces
            WHERE id = ?
            """,
            (workspace_id,),
        ).fetchone()
    return _from_row(row) if row is not None else None


def resolve_workspace(workspace_id: str, *, allow_name: bool = False) -> tuple[Workspace, Path]:
    """Resolve a registered workspace and reject a replaced or symlinked root."""
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise WorkspaceResolutionError("a registered workspace ID is required")
    try:
        workspace = get_workspace(workspace_id)
        if workspace is None and allow_name:
            _, name_key = _validate_name(workspace_id)
            with _database() as connection:
                row = connection.execute(
                    "SELECT id, name, root_path, created_at FROM workspaces WHERE name_key = ?",
                    (name_key,),
                ).fetchone()
            workspace = _from_row(row) if row is not None else None
    except ValueError as exc:
        raise WorkspaceResolutionError(str(exc)) from exc
    if workspace is None:
        raise WorkspaceResolutionError(f"workspace is not registered: {workspace_id}")

    registered_path = Path(workspace.path)
    try:
        metadata = registered_path.lstat()
        resolved = registered_path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise WorkspaceResolutionError(
            "registered workspace no longer exists or cannot be resolved"
        ) from exc
    if (
        stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISDIR(metadata.st_mode)
        or not resolved.is_dir()
        or str(resolved) != workspace.path
    ):
        raise WorkspaceResolutionError(
            "registered workspace path changed or is no longer canonical; register it again explicitly"
        )
    return workspace, resolved


def registry_status_counts() -> tuple[int, int, int]:
    """Return workspace, queued and running counts from one SQLite snapshot."""
    with _database() as connection:
        row = connection.execute(
            """SELECT (SELECT COUNT(*) FROM workspaces) AS workspaces,
                      COUNT(*) FILTER (WHERE status = 'queued') AS queued,
                      COUNT(*) FILTER (WHERE status = 'running') AS running
               FROM workflow_runs
               WHERE status IN ('queued', 'running')"""
        ).fetchone()
        return row["workspaces"], row["queued"], row["running"]


def list_workspaces() -> list[Workspace]:
    """List only explicitly registered workspaces; never discover or scan projects."""
    with _database() as connection:
        rows = connection.execute(
            """
            SELECT id, name, root_path, created_at
            FROM workspaces
            ORDER BY name_key, root_path
            """
        ).fetchall()
    return [_from_row(row) for row in rows]


def _workspace_unregister_preview(
    connection: sqlite3.Connection, row: sqlite3.Row,
) -> WorkspaceUnregisterPreview:
    workspace_id = row["id"]
    try:
        path_available = stat.S_ISDIR(Path(row["root_path"]).lstat().st_mode)
    except OSError:
        path_available = False
    project_references = int(connection.execute(
        "SELECT COUNT(*) FROM projects WHERE workspace_id = ?", (workspace_id,),
    ).fetchone()[0])
    workflow_counts = {
        item["status"]: int(item["count"])
        for item in connection.execute(
            """SELECT status, COUNT(*) AS count FROM workflow_runs
               WHERE status IN ('queued', 'running', 'awaiting_candidate')
                 AND json_valid(payload)
                 AND json_extract(payload, '$.workspace_id') = ?
               GROUP BY status""",
            (workspace_id,),
        )
    }
    queued = workflow_counts.get("queued", 0)
    running = workflow_counts.get("running", 0)
    awaiting_candidate = workflow_counts.get("awaiting_candidate", 0)
    return WorkspaceUnregisterPreview(
        id=workspace_id,
        found=True,
        name=row["name"],
        path=row["root_path"],
        path_available=path_available,
        project_references=project_references,
        queued_workflows=queued,
        running_workflows=running,
        awaiting_candidate_workflows=awaiting_candidate,
        can_unregister=not (project_references or queued or running or awaiting_candidate),
    )


def preview_workspace_unregister(workspace_id: str) -> WorkspaceUnregisterPreview:
    """Return bounded dependency metadata without mutating registry or files."""
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise ValueError("workspace ID must be a non-empty string")
    with _database() as connection:
        connection.execute("BEGIN")
        row = connection.execute(
            "SELECT id, name, root_path, created_at FROM workspaces WHERE id = ?",
            (workspace_id,),
        ).fetchone()
        if row is None:
            connection.commit()
            return WorkspaceUnregisterPreview(id=workspace_id, found=False)
        preview = _workspace_unregister_preview(connection, row)
        connection.commit()
        return preview


def unregister_workspace(workspace_id: str, confirm_name: str) -> Workspace | None:
    """Remove one workspace registration, preserving all files and run history."""
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise ValueError("workspace ID must be a non-empty string")
    if not isinstance(confirm_name, str) or not confirm_name:
        raise ValueError("exact workspace name confirmation is required")
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT id, name, root_path, created_at FROM workspaces WHERE id = ?",
            (workspace_id,),
        ).fetchone()
        if row is None:
            connection.commit()
            return None
        workspace = _from_row(row)
        if confirm_name != workspace.name:
            raise ValueError("workspace confirmation name does not match exactly")
        preview = _workspace_unregister_preview(connection, row)
        if not preview.can_unregister:
            raise WorkspaceDependencyError(preview)
        deleted = connection.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,))
        if deleted.rowcount != 1:
            raise RuntimeError("workspace registration changed during unregister")
        connection.commit()
        return workspace


def rename_workspace(workspace_id: str, name: str, confirm_name: str) -> Workspace:
    """Rename registry labels atomically while retaining registered identities."""
    normalized_name, name_key = _validate_name(name)
    if not isinstance(confirm_name, str) or not confirm_name:
        raise ValueError("exact workspace name confirmation is required")
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT id, name, root_path, created_at FROM workspaces WHERE id = ?",
            (workspace_id,),
        ).fetchone()
        if row is None:
            raise ValueError("workspace is not registered")
        workspace = _from_row(row)
        if workspace.name == normalized_name:
            return workspace
        if workspace.name != confirm_name:
            raise ValueError("workspace confirmation name does not match exactly")
        if connection.execute(
            "SELECT 1 FROM workspaces WHERE name_key = ? AND id != ?", (name_key, workspace_id),
        ).fetchone():
            raise ValueError("workspace name is already in use")
        project = connection.execute(
            "SELECT id FROM projects WHERE workspace_id = ? AND name = ?",
            (workspace_id, workspace.name),
        ).fetchone()
        if project is not None:
            other_names = connection.execute("SELECT name FROM projects WHERE id != ?", (project["id"],))
            if any(row["name"].casefold() == name_key for row in other_names):
                raise ValueError("project name is already in use")
            connection.execute("UPDATE projects SET name = ? WHERE id = ?", (normalized_name, project["id"]))
        connection.execute(
            "UPDATE workspaces SET name = ?, name_key = ? WHERE id = ?", (normalized_name, name_key, workspace_id),
        )
        connection.commit()
        return Workspace(id=workspace.id, name=normalized_name, path=workspace.path, created_at=workspace.created_at)


def _register_workspace(connection: sqlite3.Connection, name: str, canonical_path: str) -> Workspace:
    normalized_name, name_key = _validate_name(name)
    workspace_id = str(uuid.uuid4())
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    existing_path = connection.execute(
        """
        SELECT id, name, root_path, created_at
        FROM workspaces WHERE root_path = ?
        """,
        (canonical_path,),
    ).fetchone()
    if existing_path is not None:
        if existing_path["name"].casefold() != name_key:
            raise ValueError("workspace path is already registered under another name")
        return _from_row(existing_path)

    existing_name = connection.execute(
        """
        SELECT id, name, root_path, created_at
        FROM workspaces WHERE name_key = ?
        """,
        (name_key,),
    ).fetchone()
    if existing_name is not None:
        raise ValueError("workspace name is already in use")

    connection.execute(
        """
        INSERT INTO workspaces (id, name, name_key, root_path, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (workspace_id, normalized_name, name_key, canonical_path, created_at),
    )
    row = connection.execute(
        """
        SELECT id, name, root_path, created_at
        FROM workspaces WHERE id = ?
        """,
        (workspace_id,),
    ).fetchone()
    return _from_row(row)


def register_workspace(name: str, path: str | Path) -> Workspace:
    """Register one operator-selected directory, storing metadata only."""
    canonical_path = str(_canonical_workspace_path(path))
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        workspace = _register_workspace(connection, name, canonical_path)
        connection.commit()
    return workspace


def get_component_activation(root: str | Path, component_id: str) -> dict[str, str | None] | None:
    """Read the last atomically activated component identity for an MCP Lab root.

    This local record is execution state only. Callers must still match both
    versions and digests against the checked-in trusted component catalog.
    """
    canonical = str(_canonical_workspace_path(root))
    if not isinstance(component_id, str) or not component_id:
        raise ValueError("component ID must be a non-empty string")
    with _database() as connection:
        row = connection.execute(
            """SELECT active_version, active_artifact_sha256, previous_version,
                      previous_artifact_sha256
               FROM component_activations WHERE root_path = ? AND component_id = ?""",
            (canonical, component_id),
        ).fetchone()
    if row is None:
        return None
    return {
        "active_version": row["active_version"],
        "active_artifact_sha256": row["active_artifact_sha256"],
        "previous_version": row["previous_version"],
        "previous_artifact_sha256": row["previous_artifact_sha256"],
    }


def activate_component_version(
    root: str | Path,
    component_id: str,
    version: str,
    artifact_sha256: str,
    *,
    expected_active: tuple[str, str] | None | object = _ANY_COMPONENT_STATE,
) -> None:
    """Atomically record an already verified activation, preserving its predecessor.

    Verification, health probing and trust-catalog membership are deliberately
    the caller's responsibility; the SQLite record is never an authorization.
    """
    import re

    canonical = str(_canonical_workspace_path(root))
    if not isinstance(component_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", component_id):
        raise ValueError("component ID is invalid")
    if not isinstance(version, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,63}", version):
        raise ValueError("component version is invalid")
    if not isinstance(artifact_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", artifact_sha256):
        raise ValueError("component artifact SHA-256 is invalid")

    activated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        previous = connection.execute(
            """SELECT active_version, active_artifact_sha256
               FROM component_activations WHERE root_path = ? AND component_id = ?""",
            (canonical, component_id),
        ).fetchone()
        if expected_active is not _ANY_COMPONENT_STATE:
            observed = (
                (previous["active_version"], previous["active_artifact_sha256"])
                if previous is not None
                else None
            )
            if observed != expected_active:
                connection.rollback()
                raise RuntimeError("component activation changed concurrently; recheck candidate health")
        if previous is not None and (
            previous["active_version"], previous["active_artifact_sha256"]
        ) == (version, artifact_sha256):
            connection.commit()
            return
        connection.execute(
            """INSERT INTO component_activations (
                   root_path, component_id, active_version, active_artifact_sha256,
                   previous_version, previous_artifact_sha256, activated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(root_path, component_id) DO UPDATE SET
                   previous_version = component_activations.active_version,
                   previous_artifact_sha256 = component_activations.active_artifact_sha256,
                   active_version = excluded.active_version,
                   active_artifact_sha256 = excluded.active_artifact_sha256,
                   activated_at = excluded.activated_at""",
            (
                canonical, component_id, version, artifact_sha256,
                previous["active_version"] if previous else None,
                previous["active_artifact_sha256"] if previous else None,
                activated_at,
            ),
        )
        connection.commit()
