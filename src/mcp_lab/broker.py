"""Host Execution Broker.

A separate, bounded execution service between the hardened MCP Lab Core and
Docker. The broker runs as its own non-root process, listens on a local Unix
Domain Socket, and is the single execution path for Docker-backed workers.

For every request it authorizes (OS-level socket access and peer identity,
plus a registered workspace, an allowlisted image, argv-only execution, paths
confined to the execution root, and bounded limits), launches and supervises
one isolated container per task through a fixed argv template, enforces
resource limits, audits every operation, supports cancellation, and recovers
in-flight work after a crash. The broker is scoped to the execution root and
never runs an arbitrary host command: its only host-side execution surface is
the fixed ``docker`` argv template assembled from validated parts, plus one
explicit Git object/ref publication operation. The Git operation uses a temporary
index, fixed Git subcommands and compare-and-swap ref creation; it never checks
out files or writes to the user's worktree/index.

The hardened container flags themselves live in :mod:`mcp_lab.docker_worker`,
which this module calls as its execution backend rather than re-implementing.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import struct
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from mcp_lab._process import run_bounded_process, _safe_directory_environment
from mcp_lab.resources import RUN_CPUS, RUN_MEMORY_BYTES, RUN_PIDS_LIMIT, cpu_budget, cpu_budget_number

_IMAGE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/@-]{0,255}\Z")
_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
_MAX_ARGV = 64
_MAX_ARG_LEN = 4096
_MAX_INPUTS = 32
_MAX_LINE = 4 << 20  # bounded 4 MiB request/response line for patch transfer
_CONTROL_CONNECTION_RESERVE = 16  # IPC management headroom, not a Worker limit
_MAX_RESULT_BYTES = 2 * 1024 * 1024
_OPERATIONS = frozenset({
    "worker.start", "worker.status", "worker.cancel", "worker.result", "health",
    "workspace.git.publish", "workspace.git.merge",
})
_STATE_CHANGING_OPERATIONS = frozenset({
    "worker.start", "worker.cancel", "workspace.git.publish", "workspace.git.merge",
})
_RUN_ID = re.compile(r"[0-9a-f]{32}\Z")
_MAX_LOCAL_PATCH_BYTES = 2 * 1024 * 1024
_MAX_LOCAL_PATCH_B64_CHARS = 3_000_000
_TERMINAL_STATES = frozenset({"done", "failed", "cancelled", "interrupted"})
# Bounded retention for finished workers: the registry keeps the most recent
# terminal workers for result retrieval, then evicts the oldest.
_MAX_RETAINED_TERMINAL_WORKERS = 256


class BrokerError(ValueError):
    """A broker request was refused; the refusal is typed and audited."""

    def __init__(self, message: str, *, code: str = "denied"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class BrokerConfig:
    """Where the broker listens, what it may run, and its bounds."""

    socket_path: Path
    execution_root: Path
    data_dir: Path
    workspace_root: Path | None = None
    docker_endpoint: str = "unix:///var/run/docker.sock"
    image_allowlist: tuple[str, ...] = ()
    max_memory_bytes: int = 8 * 1024 * 1024 * 1024
    max_cpus: float = 8.0
    max_timeout_seconds: int = 3600
    max_pids_limit: int = 256
    # Independent aggregate admission: the broker protects its own total
    # resource budget even against an unbounded or misbehaving coordinator.
    max_concurrent_workers: int = 0  # legacy optional operator override; zero = resource-only
    max_total_cpus: float = 8.0
    max_total_memory_bytes: int = 8 * 1024 * 1024 * 1024
    max_total_pids: int = 256
    max_connections: int | None = None
    live_host_guard: bool = False
    allowed_peer_uids: tuple[int, ...] = ()  # empty = any peer that can reach the socket
    # Host adapter defaults to namespace root; the rootless sidecar uses
    # the same non-root UID/GID as Broker and adds only the Docker socket group.
    rootless_worker_user: str = "0:0"
    rootless_worker_groups: tuple[int, ...] = ()
    # Group shared with rootless dockerd for bind-source traversal. The Broker
    # must belong to it; workers receive the same supplementary group.
    staging_gid: int | None = None

    def __post_init__(self) -> None:
        if type(self.max_concurrent_workers) is not int or self.max_concurrent_workers < 0:
            raise ValueError("broker max_concurrent_workers must be nonnegative")
        if self.max_connections is not None and (
            type(self.max_connections) is not int or self.max_connections < 1
        ):
            raise ValueError("broker max_connections must be positive")
        value = self.rootless_worker_user
        if (
            not isinstance(value, str)
            or not re.fullmatch(r"[0-9]{1,5}:[0-9]{1,5}", value)
            or any(int(part) > 65535 for part in value.split(":"))
        ):
            raise ValueError("rootless_worker_user must be a numeric UID:GID pair in the range 0..65535")
        if any(not isinstance(group, int) or group < 0 or group > 65535
               for group in self.rootless_worker_groups):
            raise ValueError("rootless_worker_groups must contain numeric GIDs in the range 0..65535")
        # staging_gid names the shared staging/execution group on the host: a
        # non-rootless broker uses a host GID (e.g. the Docker socket group),
        # which may exceed the 16-bit container GID range that applies to
        # rootless_worker_groups.
        if self.staging_gid is not None and (
            not isinstance(self.staging_gid, int) or self.staging_gid < 0 or self.staging_gid > 2147483647
        ):
            raise ValueError("staging_gid must be a numeric GID in the range 0..2147483647")


@dataclass
class _Worker:
    """One in-flight (or recently finished) worker, tracked for cancel/recover."""

    worker_id: str
    idempotency_key: str
    request_digest: str
    container: str
    workspace_id: str | None
    image: str
    state: str = "running"
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    result_retrieved: bool = False
    started_at: float = field(default_factory=time.time)
    lock: threading.Lock = field(default_factory=threading.Lock)


def _bounded_text(value: Any, *, name: str, limit: int) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise BrokerError(f"{name} must be a non-empty string of at most {limit} characters")
    return value


def _confine(path_value: Any, root: Path, *, name: str) -> Path:
    """Resolve *path_value* and require it to stay inside the execution root.

    Symlinks are resolved, so a link that points out of the root is refused;
    ``..`` traversal is normalized away. The staged work areas are written by
    the trusted Core, so this is defence in depth rather than the only gate.
    """
    if not isinstance(path_value, str) or not path_value:
        raise BrokerError(f"{name} must be a non-empty path string")
    candidate = Path(path_value)
    if not candidate.is_absolute():
        raise BrokerError(f"{name} must be an absolute path inside the execution root")
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise BrokerError(f"{name} could not be resolved: {exc}") from exc
    root_resolved = root.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise BrokerError(f"{name} escapes the execution root")
    if not resolved.exists():
        raise BrokerError(f"{name} does not exist")
    return resolved


def _validate_argv(argv: Any) -> list[str]:
    if not isinstance(argv, list) or not argv:
        raise BrokerError("argv must be a non-empty list of strings")
    if len(argv) > _MAX_ARGV:
        raise BrokerError(f"argv may hold at most {_MAX_ARGV} elements")
    for element in argv:
        if (
            not isinstance(element, str)
            or not element
            or "\x00" in element
            or len(element) > _MAX_ARG_LEN
        ):
            raise BrokerError("argv elements must be non-empty strings without NUL")
    return list(argv)


def configured_worker_images(cli_images: list[str], extra_json: str = "") -> tuple[str, ...]:
    """Combine exact operator-owned image references without granting a wildcard."""
    if len(extra_json) > 32768:
        raise ValueError("MCP_LAB_WORKER_IMAGES_JSON exceeds the size limit")
    try:
        extra = json.loads(extra_json) if extra_json else []
    except ValueError as exc:
        raise ValueError("MCP_LAB_WORKER_IMAGES_JSON must be a JSON array") from exc
    if not isinstance(extra, list) or len(extra) > 128:
        raise ValueError("MCP_LAB_WORKER_IMAGES_JSON must be an array of at most 128 images")
    images = [*cli_images, *extra]
    if any(not isinstance(image, str) or not _IMAGE.fullmatch(image) for image in images):
        raise ValueError("worker image allowlist contains an invalid exact image reference")
    return tuple(dict.fromkeys(images))


def _validate_image(image: Any, allowlist: tuple[str, ...]) -> str:
    if not isinstance(image, str) or not _IMAGE.fullmatch(image):
        raise BrokerError("invalid Docker worker image reference")
    # Fail closed: an empty allowlist permits nothing.
    if image not in allowlist:
        raise BrokerError(f"image is not allowlisted: {image}")
    return image


_COMMIT_SHA = re.compile(r"[0-9a-f]{40}\Z|[0-9a-f]{64}\Z")
_PROBE_ENVIRONMENT = {
    "PATH": os.defpath, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
}


def _git_probe(path: Path, environment: dict[str, str], *arguments: str) -> str:
    from mcp_lab._process import ProcessRunnerError

    try:
        result = run_bounded_process(
            ["git", "-C", str(path), *arguments],
            cwd=path, environment=environment, timeout_seconds=30,
            max_total_output_bytes=65536,
        )
    except (ProcessRunnerError, OSError) as exc:
        raise BrokerError(f"the Git binding probe failed: {exc}", code="binding") from exc
    if result.returncode != 0:
        raise BrokerError(
            f"the Git binding probe failed ({arguments[0]}): exit {result.returncode}",
            code="binding")
    return result.stdout


def _checkout_git_state(checkout: Path) -> tuple[str, str, str]:
    """Pin the exact Git state of a checkout: HEAD commit, tree and status.

    The triple covers tracked modifications, index changes and untracked or
    ignored files: any difference between two readings is a substitution.
    """
    environment = dict(_PROBE_ENVIRONMENT, HOME=str(checkout), **_safe_directory_environment())
    head = _git_probe(checkout, environment, "rev-parse", "HEAD").strip()
    tree = _git_probe(checkout, environment, "write-tree").strip()
    status = _git_probe(
        checkout, environment, "status", "--porcelain", "--untracked-files=normal")
    if not _COMMIT_SHA.fullmatch(head):
        raise BrokerError(
            "the worker checkout does not belong to the registered workspace",
            code="binding")
    return head, tree, status


def _fetch_provenance(checkout: Path) -> tuple[str, str] | None:
    """The (source, recorded commit) of the staging fetch, when Git recorded one."""
    fetch_head = checkout / ".git" / "FETCH_HEAD"
    if fetch_head.is_symlink() or not fetch_head.is_file():
        return None
    try:
        content = fetch_head.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in content.splitlines():
        if " of " not in line:
            continue
        source = line.rsplit(" of ", 1)[-1].strip().strip("'\"")
        recorded = line.split(None, 1)[0].strip()
        return source, recorded if _COMMIT_SHA.fullmatch(recorded) else ""
    return None


def _require_staged_only_differences(status: str) -> None:
    """Every difference from HEAD must be a staged index change.

    The legitimate candidate is applied with `git apply --index`, so unstaged
    worktree modifications and untracked strays never occur in the product
    flow and mark hand-forged content.
    """
    for line in status.splitlines():
        if not line.strip():
            continue
        flags = line[:2]
        if len(flags) < 2 or "?" in flags or flags[1] != " ":
            raise BrokerError(
                "the worker checkout contains unstaged or untracked differences; "
                "the candidate must be applied to the index",
                code="binding")


def _verify_checkout_binding(
    checkout: Path, workspace_root: Path, expected_tree: str,
) -> None:
    """Prove the worker checkout was derived from the registered workspace.

    Required signals, all bounded fixed-argv Git probes:
    1. a standalone Git repository shaped exactly like the coordinator's
       depth-1 staging fetch: shallow history, no configured remotes and no
       foreign object store through alternates;
    2. the fetch source recorded in `.git/FETCH_HEAD` references the
       registered workspace root and its recorded commit equals HEAD;
    3. the HEAD commit exists both in the checkout's own object store and in
       the registered workspace object store;
    4. every difference from HEAD is a staged index change;
    5. the checkout's tree equals the tree the Core verified and declared
       for this execution attempt (`expected_tree`).

    The supplied workspace ID alone is never sufficient proof, and a checkout
    staged from another project fails even when both repositories share
    commits. Content beyond these signals is pinned by the broker-owned
    staging copy (`_stage_checkout`): the worker bind mount never observes
    the coordinator-owned staging directory again, and the copy is re-checked
    against the declared verified tree. The remaining trust boundary is the
    Core itself: the intended candidate is known only to the Core, so a
    compromised Core can declare a forged tree; containment is the isolated
    worker, the frozen verified copy and the audited declaration.
    """
    git_dir = checkout / ".git"
    if git_dir.is_symlink() or not git_dir.is_dir():
        raise BrokerError(
            "the worker checkout must be a standalone Git repository", code="binding")
    if (git_dir / "objects" / "info" / "alternates").exists():
        raise BrokerError(
            "the worker checkout must not use a foreign object store", code="binding")
    if not (git_dir / "shallow").is_file():
        raise BrokerError(
            "the worker checkout must be a depth-1 staging fetch", code="binding")
    environment = dict(_PROBE_ENVIRONMENT, HOME=str(checkout), **_safe_directory_environment())
    if _git_probe(checkout, environment, "remote").strip():
        raise BrokerError(
            "the worker checkout must not configure remotes", code="binding")
    provenance = _fetch_provenance(checkout)
    if provenance is None:
        raise BrokerError(
            "the worker checkout was not fetched from the registered workspace",
            code="binding")
    source, recorded = provenance
    if not source or Path(source).resolve() != workspace_root.resolve():
        raise BrokerError(
            "the worker checkout was not fetched from the registered workspace",
            code="binding")
    head, tree, status = _checkout_git_state(checkout)
    if recorded and recorded != head:
        raise BrokerError(
            "the recorded fetch commit does not match the worker checkout HEAD",
            code="binding")
    if tree != expected_tree:
        raise BrokerError(
            "the worker checkout does not match the tree verified for this attempt",
            code="binding")
    from mcp_lab._process import ProcessRunnerError

    try:
        local_object = run_bounded_process(
            ["git", "-C", str(checkout), "cat-file", "-e", f"{head}^{{commit}}"],
            cwd=checkout, environment=environment, timeout_seconds=15,
            max_total_output_bytes=4096,
        ).returncode == 0
        workspace_object = run_bounded_process(
            # The root is resolved from the registered workspace, not request argv.
            # Trust only that exact root for this read-only object probe.
            ["git", "-C", str(workspace_root), "-c", f"safe.directory={workspace_root}",
             "cat-file", "-e", f"{head}^{{commit}}"],
            cwd=workspace_root, environment=environment, timeout_seconds=30,
            max_total_output_bytes=4096,
        ).returncode == 0
    except (ProcessRunnerError, OSError) as exc:
        raise BrokerError(
            f"the worker checkout binding probe failed: {exc}", code="binding") from exc
    if not local_object:
        raise BrokerError(
            "the worker checkout HEAD object is missing from its own store",
            code="binding")
    if not workspace_object:
        raise BrokerError(
            "the worker checkout does not belong to the registered workspace",
            code="binding")
    _require_staged_only_differences(status)

def _validate_limits(limits: Any, config: BrokerConfig) -> dict[str, Any]:
    if limits is None:
        limits = {}
    if not isinstance(limits, dict):
        raise BrokerError("limits must be an object")
    memory = limits.get("memory_bytes", RUN_MEMORY_BYTES)
    cpus = limits.get("cpus", RUN_CPUS)
    timeout = limits.get("timeout_seconds", 180)
    pids = limits.get("pids_limit", RUN_PIDS_LIMIT)
    for name, value, upper in (
        ("memory_bytes", memory, config.max_memory_bytes),
        ("cpus", cpus, config.max_cpus),
        ("timeout_seconds", timeout, config.max_timeout_seconds),
        ("pids_limit", pids, config.max_pids_limit),
    ):
        if name == "cpus" and isinstance(value, float) and not math.isfinite(value):
            raise BrokerError("cpus must be finite", code="invalid")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise BrokerError(f"{name} must be positive and numeric", code="invalid")
        if value > upper:
            # Format the message consistently with the reservation function
            if name == "cpus":
                # Do not coerce arbitrary-size JSON integers to float, even here.
                requested = ("an out-of-range CPU count" if isinstance(value, int) and value.bit_length() > 53
                             else f"{value:.1f} CPUs")
                msg = f"cpus: the worker requests {requested} but the broker's maximum is {upper:.1f} CPUs — this request can never be satisfied"
            elif name == "memory_bytes":
                msg = f"memory_bytes: the worker requests {value} bytes of memory but the broker's maximum is {upper} bytes — this request can never be satisfied"
            elif name == "pids_limit":
                msg = f"pids_limit: the worker requests {value} PIDs but the broker's maximum is {upper} PIDs — this request can never be satisfied"
            else:
                msg = f"{name}: must be at most {upper} but request is {value} — this request can never be satisfied"
            raise BrokerError(msg, code="resource_impossible")
    if not isinstance(memory, int):
        raise BrokerError("memory_bytes must be an integer", code="invalid")
    if not isinstance(timeout, int):
        raise BrokerError("timeout_seconds must be an integer", code="invalid")
    if not isinstance(pids, int):
        raise BrokerError("pids_limit must be an integer", code="invalid")
    return {
        "memory_bytes": memory,
        "cpus": cpus,
        "timeout_seconds": timeout,
        "pids_limit": pids,
    }



def _validate_inputs(inputs: Any, root: Path) -> dict[str, Path]:
    if inputs is None:
        return {}
    if not isinstance(inputs, dict):
        raise BrokerError("inputs must be an object mapping names to paths")
    if len(inputs) > _MAX_INPUTS:
        raise BrokerError(f"inputs may hold at most {_MAX_INPUTS} entries")
    cleaned: dict[str, Path] = {}
    for name, path in inputs.items():
        if not isinstance(name, str) or not _KEY.fullmatch(name):
            raise BrokerError("input names must be simple identifiers")
        cleaned[name] = _confine(path, root, name=f"input {name}")
    return cleaned


def _digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class BrokerStore:
    """SQLite persistence for in-flight worker intents and the audit trail."""

    def __init__(self, data_dir: Path):
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._path = data_dir / "broker.sqlite3"
        self._lock = threading.Lock()
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS broker_intents (
                    worker_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    workspace_id TEXT,
                    image TEXT,
                    container TEXT,
                    state TEXT NOT NULL,
                    exit_code INTEGER,
                    started_at REAL,
                    finished_at REAL,
                    result_stdout BLOB,
                    result_stderr BLOB
                );
                CREATE UNIQUE INDEX IF NOT EXISTS broker_intents_key
                    ON broker_intents (idempotency_key, request_digest);
                CREATE TABLE IF NOT EXISTS broker_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    peer_uid INTEGER,
                    peer_pid INTEGER,
                    operation TEXT NOT NULL,
                    request_digest TEXT,
                    workspace_id TEXT,
                    image TEXT,
                    outcome TEXT NOT NULL,
                    detail TEXT,
                    duration_ms REAL
                );
                CREATE TABLE IF NOT EXISTS broker_reservations (
                    worker_id TEXT PRIMARY KEY,
                    cpus REAL NOT NULL,
                    memory_bytes INTEGER NOT NULL,
                    pids INTEGER NOT NULL,
                    reserved_at REAL NOT NULL
                );
                """
            )

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self._path, timeout=30)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            with connection:
                yield connection
        finally:
            connection.close()

    def find_intent(self, idempotency_key: str, digest: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM broker_intents WHERE idempotency_key = ? AND request_digest = ?",
                (idempotency_key, digest),
            ).fetchone()
        return dict(row) if row else None

    def find_intent_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM broker_intents WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
        return dict(row) if row else None

    def record_intent(self, worker: _Worker) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT OR REPLACE INTO broker_intents
                   (worker_id, idempotency_key, request_digest, workspace_id, image,
                    container, state, exit_code, started_at, finished_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    worker.worker_id, worker.idempotency_key, worker.request_digest,
                    worker.workspace_id, worker.image, worker.container, worker.state,
                    worker.exit_code, worker.started_at, None,
                ),
            )

    def finish_intent(self, worker: _Worker) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """UPDATE broker_intents
                   SET state = ?, exit_code = ?, finished_at = ?,
                       result_stdout = ?, result_stderr = ?
                   WHERE worker_id = ?""",
                (
                    worker.state, worker.exit_code, time.time(),
                    worker.stdout[:_MAX_RESULT_BYTES], worker.stderr[:_MAX_RESULT_BYTES],
                    worker.worker_id,
                ),
            )

    def running_intents(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM broker_intents WHERE state = 'running'"
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_interrupted(self, worker_id: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE broker_intents SET state = 'interrupted', finished_at = ? WHERE worker_id = ?",
                (time.time(), worker_id),
            )

    def try_reserve(
        self, worker_id: str, *, cpus: float, memory_bytes: int, pids: int,
        max_concurrent_workers: int, max_total_cpus: float,
        max_total_memory_bytes: int, max_total_pids: int,
        host_memory_headroom: int | None = None,
    ) -> tuple[str | None, str | None]:
        """Atomically reserve one worker's share of the aggregate budgets.

        Returns (refusal_reason, refusal_type) where:
        - refusal_reason is None and refusal_type is None when the reservation was recorded
        - refusal_type is "impossible" when the requested resources exceed the broker's maximum budget
          (this will NEVER succeed regardless of current usage)
        - refusal_type is "temporary" when the requested resources fit the maximum but current usage
          + requested exceeds it (this MIGHT succeed later when other workers complete)

        The aggregate budget check and insert share one IMMEDIATE transaction, so
        parallel starts can never jointly oversubscribe the broker budgets.
        """
        # Hard limits depend only on this request and the configured maximums.
        # Reject impossible requests without opening SQLite or taking a write lock.
        requested_cpu, maximum_cpu = cpu_budget(cpus), cpu_budget(max_total_cpus)
        if requested_cpu > maximum_cpu:
            return (
                f"cpus: the worker requests {cpus:.1f} CPUs but the broker's maximum is "
                f"{max_total_cpus:.1f} CPUs — this request can never be satisfied",
                "impossible",
            )
        if memory_bytes > max_total_memory_bytes:
            return (
                f"memory_bytes: the worker requests {memory_bytes} bytes of memory but the broker's "
                f"maximum is {max_total_memory_bytes} bytes — this request can never be satisfied",
                "impossible",
            )
        if pids > max_total_pids:
            return (
                f"pids_limit: the worker requests {pids} PIDs but the broker's maximum is "
                f"{max_total_pids} PIDs — this request can never be satisfied",
                "impossible",
            )

        with self._lock, self._connect() as connection:
            connection.isolation_level = None
            connection.execute("BEGIN IMMEDIATE")
            try:
                totals = self._reservation_totals(connection)
                refusal = None
                if max_concurrent_workers and totals["workers"] >= max_concurrent_workers:
                    refusal = f"the broker already runs {totals['workers']} workers"
                elif totals["cpus"] + requested_cpu > maximum_cpu:
                    refusal = "the worker CPU budget would exceed the broker total"
                elif totals["memory_bytes"] + memory_bytes > max_total_memory_bytes:
                    refusal = "the worker memory budget would exceed the broker total"
                elif host_memory_headroom is not None and totals["memory_bytes"] + memory_bytes > host_memory_headroom:
                    refusal = "current host memory headroom is insufficient"
                elif totals["pids"] + pids > max_total_pids:
                    refusal = "the worker PIDs budget would exceed the broker total"

                if refusal is None:
                    connection.execute(
                        "INSERT INTO broker_reservations"
                        " (worker_id, cpus, memory_bytes, pids, reserved_at)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (worker_id, cpus, memory_bytes, pids, time.time()),
                    )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            return (refusal, "temporary" if refusal is not None else None)


    def release(self, worker_id: str) -> int:
        """Release one reservation; a repeated release is a safe no-op."""
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM broker_reservations WHERE worker_id = ?", (worker_id,))
            return cursor.rowcount

    def release_all(self) -> int:
        """Drop every persisted reservation.

        A restarted broker has no in-memory workers, so every stored
        reservation is orphaned by definition and must never leak budget.
        """
        with self._lock, self._connect() as connection:
            cursor = connection.execute("DELETE FROM broker_reservations")
            return cursor.rowcount

    @staticmethod
    def _reservation_totals(connection: sqlite3.Connection) -> dict[str, int | Fraction]:
        # One snapshot. Group equal REAL values, then parse each distinct
        # value in Python: SQLite's text conversion can drop significant
        # digits and SUM(REAL) cannot safely decide a decimal boundary.
        totals = {"workers": 0, "cpus": Fraction(0), "memory_bytes": 0, "pids": 0}
        for cpus, workers, memory, pids in connection.execute(
            "SELECT cpus, COUNT(*), SUM(memory_bytes), SUM(pids)"
            " FROM broker_reservations GROUP BY cpus"
        ):
            totals["workers"] += workers
            totals["cpus"] += cpu_budget(cpus) * workers
            totals["memory_bytes"] += memory
            totals["pids"] += pids
        return totals

    def current_totals(self) -> dict[str, int | Fraction]:
        """Read-only exact snapshot for capacity reporting."""
        with self._lock, self._connect() as connection:
            return self._reservation_totals(connection)

    def audit(
        self, *, peer_uid: int | None, peer_pid: int | None, operation: str,
        digest: str | None, workspace_id: str | None, image: str | None,
        outcome: str, detail: str | None = None, duration_ms: float | None = None,
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO broker_audit
                   (ts, peer_uid, peer_pid, operation, request_digest, workspace_id,
                    image, outcome, detail, duration_ms)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    time.time(), peer_uid, peer_pid, operation, digest, workspace_id,
                    image, outcome, detail, duration_ms,
                ),
            )


class BrokerService:
    """Authorization, execution, audit, cancellation and recovery for workers."""

    def __init__(self, config: BrokerConfig, *, home: Path | None = None):
        self.config = config
        self._staging_gid = config.staging_gid if config.staging_gid is not None else os.getgid()
        if self._staging_gid not in {os.getgid(), *os.getgroups()}:
            raise ValueError("broker process must be a member of staging_gid for Docker bind-source access")
        if config.execution_root.is_symlink():
            raise ValueError("broker execution_root must not be a symlink")
        execution_root_created = not config.execution_root.exists()
        config.execution_root.mkdir(mode=0o710, parents=True, exist_ok=True)
        self._execution_root = config.execution_root.resolve(strict=True)
        if execution_root_created:
            os.chown(self._execution_root, -1, self._staging_gid)
            os.chmod(self._execution_root, 0o2710)
        execution_info = self._execution_root.lstat()
        if (
            not stat.S_ISDIR(execution_info.st_mode)
            or execution_info.st_gid != self._staging_gid
            or not (stat.S_IMODE(execution_info.st_mode) & stat.S_IXGRP)
            or not os.access(self._execution_root, os.W_OK | os.X_OK)
        ):
            raise ValueError(
                "broker execution_root must be writable by Broker and group-traversable "
                "by the Docker daemon; prepare the shared state directory first"
            )
        if config.workspace_root is not None:
            workspace_root = config.workspace_root.resolve(strict=True)
            if not workspace_root.is_dir():
                raise ValueError("broker workspace_root must be an existing directory")
        self._store = BrokerStore(config.data_dir)
        self._home = home
        self._owns_home = home is None
        if self._home is None:
            # Docker resolves bind-mount sources on the host, not inside this
            # process namespace. Keep staging under the configured execution
            # root so a sidecar can expose the same absolute host path.
            self._home = self._execution_root / "broker-home"
            if self._home.is_symlink() or (self._home.exists() and not self._home.is_dir()):
                raise ValueError("broker private home must be a real directory, not a symlink or file")
            created = not self._home.exists()
            self._home.mkdir(mode=0o700, parents=True, exist_ok=True)
            if created:
                # A setgid parent (execution_root 2770) leaks the setgid bit
                # into new children; force the owner-only mode the check below
                # requires. Pre-existing directories are validated, not repaired.
                os.chmod(self._home, 0o700)
            info = self._home.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700
            ):
                raise ValueError(
                    "broker private home must be an owner-only directory under execution_root"
                )
        self._staging_root = self._execution_root / "broker-staging"
        if self._staging_root.is_symlink() or (
            self._staging_root.exists() and not self._staging_root.is_dir()
        ):
            raise ValueError("broker staging root must be a real directory, not a symlink or file")
        self._staging_root.mkdir(mode=0o2750, parents=True, exist_ok=True)
        staging_info = self._staging_root.lstat()
        if not stat.S_ISDIR(staging_info.st_mode) or staging_info.st_uid != os.getuid():
            raise ValueError("broker staging root must be owned by the Broker identity")
        if staging_info.st_gid != self._staging_gid:
            os.chown(self._staging_root, -1, self._staging_gid)
        os.chmod(self._staging_root, 0o2750)
        self._workers: dict[str, _Worker] = {}
        self._lock = threading.Lock()
        self._rootless = self._detect_rootless()
        self.reconcile()

    def close(self) -> None:
        import shutil

        shutil.rmtree(self._staging_root, ignore_errors=True)
        if self._owns_home:
            shutil.rmtree(self._home, ignore_errors=True)

    # -- recovery ---------------------------------------------------------
    def reconcile(self) -> int:
        """Recover from a previous life: drop orphaned reservations, remove
        orphaned containers and mark their intents interrupted. A restarted
        broker has no in-memory workers, so every stored reservation is an
        orphan by definition (crash-safe budget restoration)."""
        self._store.release_all()
        # A previous life may have left staging copies behind; the broker
        # private storage is only ever written by this service.
        import shutil

        shutil.rmtree(self._staging_root, ignore_errors=True)
        self._staging_root.mkdir(mode=0o2750, parents=True, exist_ok=True)
        os.chown(self._staging_root, -1, self._staging_gid)
        os.chmod(self._staging_root, 0o2750)
        recovered = 0
        for intent in self._store.running_intents():
            container = intent.get("container")
            if container:
                try:
                    self._remove_container(str(container))
                except (BrokerError, OSError):
                    # The container could not be removed (for example the
                    # Docker CLI is briefly unavailable); the intent is still
                    # marked interrupted and reconciliation is best-effort.
                    pass
            self._store.mark_interrupted(str(intent["worker_id"]))
            recovered += 1
        return recovered

    def _remove_container(self, container: str) -> None:
        docker = self._docker_cli()
        run_bounded_process(
            [docker, "--host", self.config.docker_endpoint, "rm", "-f", container],
            cwd=self._home, environment=self._environment(), timeout_seconds=15,
            max_total_output_bytes=4096,
        )

    def _docker_cli(self) -> str:
        import shutil

        docker = shutil.which("docker", path=os.defpath)
        if docker is None:
            raise BrokerError("Docker CLI is required for isolated execution", code="unavailable")
        return docker

    def _environment(self) -> dict[str, str]:
        return {"PATH": os.defpath, "HOME": str(self._home), "DOCKER_CONFIG": str(self._home)}

    def _detect_rootless(self) -> bool:
        """One-time structured probe: is the configured Docker daemon rootless?

        Rootless worker identity is operator-configurable. The host-side
        Broker adapter defaults to namespace root (--user 0:0), which maps to
        the daemon account; a Compose sidecar must set the worker UID/GID to
        its own mapped non-root identity so the Worker can read the
        Broker-owned staging tree without running as namespace root. Rootful
        workers keep the explicit non-root host user.
        The signal is structured (SecurityOptions), never text-scraped, and an
        undetectable daemon degrades to the rootful default.
        """
        try:
            result = run_bounded_process(
                [self._docker_cli(), "--host", self.config.docker_endpoint, "info",
                 "--format", "{{json .SecurityOptions}}"],
                cwd=self._home, environment=self._environment(), timeout_seconds=15,
                max_total_output_bytes=4096,
            )
            options = json.loads(result.stdout or "[]")
            if not isinstance(options, list):
                return False
            return any("rootless" in str(option) for option in options)
        except Exception:  # noqa: BLE001 - undetectable degrades to rootful default
            return False

    # -- authorization ----------------------------------------------------
    def _authorize_peer(self, peer_uid: int | None, peer_pid: int | None) -> None:
        allowed = self.config.allowed_peer_uids
        if allowed and peer_uid not in allowed:
            raise BrokerError(f"peer uid {peer_uid} is not allowed", code="forbidden")

    def _require_workspace(self, workspace_id: Any) -> tuple[str, Path]:
        from mcp_lab.state import resolve_workspace

        if not isinstance(workspace_id, str) or not workspace_id:
            raise BrokerError("workspace_id is required")
        try:
            resolved, root = resolve_workspace(workspace_id)
        except Exception as exc:  # WorkspaceResolutionError and friends
            raise BrokerError(f"workspace is not registered: {workspace_id}", code="forbidden") from exc
        return resolved.id, root

    # -- operations -------------------------------------------------------
    def handle(self, request: dict[str, Any], *, peer_uid: int | None, peer_pid: int | None) -> dict[str, Any]:
        operation = request.get("operation")
        if not isinstance(operation, str) or operation not in _OPERATIONS:
            raise BrokerError("unknown or missing operation")
        digest = _digest(request)
        workspace_id = request.get("workspace_id") if isinstance(request.get("workspace_id"), str) else None
        image = request.get("image") if isinstance(request.get("image"), str) else None
        started = time.monotonic()
        outcome = "ok"
        detail: str | None = None
        try:
            self._authorize_peer(peer_uid, peer_pid)
            if operation == "worker.start":
                result, detail = self._start_worker(request)
            else:
                result = self._dispatch(operation, request)
        except BrokerError as exc:
            outcome, detail = "denied", str(exc)
            raise
        except Exception as exc:  # noqa: BLE001 - audited as an error, re-raised typed
            outcome, detail = "error", f"{type(exc).__name__}: {exc}"
            raise BrokerError(f"broker failure: {exc}", code="error") from exc
        finally:
            duration_ms = (time.monotonic() - started) * 1000
            try:
                self._store.audit(
                    peer_uid=peer_uid, peer_pid=peer_pid, operation=str(operation),
                    digest=digest, workspace_id=workspace_id, image=image,
                    outcome=outcome, detail=detail, duration_ms=duration_ms,
                )
            except Exception as exc:  # noqa: BLE001
                if outcome == "ok" and operation in _STATE_CHANGING_OPERATIONS:
                    # Fail closed: a successful state-changing operation must
                    # never go unrecorded. The caller sees the audit failure;
                    # crash recovery reconciles any worker already launched.
                    raise BrokerError(
                        f"state-changing operation could not be audited: {exc}",
                        code="error",
                    ) from exc
                # An audit failure on a read or a refused operation is non-fatal.
        return result

    def capacity(self) -> dict[str, Any]:
        """Read-only capacity snapshot for coordinator synchronization.

        Returns current aggregate reservations alongside configured limits and
        the remaining available slots for each budget dimension. The coordinator
        uses this to avoid dispatching workers the broker will refuse, without
        ever replacing the broker's own admission control.
        """
        totals = self._store.current_totals()
        config = self.config
        free_cpu = max(Fraction(0), cpu_budget(config.max_total_cpus) - totals["cpus"])
        available = {
            "workers": max(0, config.max_concurrent_workers - totals["workers"]) if config.max_concurrent_workers else None,
            "cpus": cpu_budget_number(free_cpu, round_up=False),
            "memory_bytes": max(0, config.max_total_memory_bytes - totals["memory_bytes"]),
            "pids": max(0, config.max_total_pids - totals["pids"]),
        }
        host_headroom = self._host_memory_headroom()
        if host_headroom is not None:
            available["memory_bytes"] = min(
                available["memory_bytes"], max(0, host_headroom - totals["memory_bytes"])
            )
        standard_slots = min(
            free_cpu // RUN_CPUS,
            available["memory_bytes"] // RUN_MEMORY_BYTES,
            available["pids"] // RUN_PIDS_LIMIT,
        )
        if available["workers"] is not None:
            standard_slots = min(standard_slots, available["workers"])
        return {
            "status": "ok",
            "current": {**totals, "cpus": cpu_budget_number(totals["cpus"], round_up=True)},
            "limits": {
                "max_concurrent_workers": config.max_concurrent_workers,
                "max_total_cpus": config.max_total_cpus,
                "max_total_memory_bytes": config.max_total_memory_bytes,
                "max_total_pids": config.max_total_pids,
            },
            "available": available,
            "effective_worker_slots": standard_slots,
        }

    def _host_memory_headroom(self) -> int | None:
        if not self.config.live_host_guard:
            return None
        from mcp_lab.resources import host_memory_headroom
        # An unreadable host probe must not allow unbounded new allocations.
        return host_memory_headroom()

    def _publish_workspace_branch(self, request: dict[str, Any]) -> dict[str, Any]:
        """Create a verified local branch without touching the source worktree or index."""
        if request.get("confirmed") is not True:
            raise BrokerError("local Git publication requires explicit confirmation", code="forbidden")
        workspace_id, root = self._require_workspace(request.get("workspace_id"))
        run_id = request.get("run_id")
        attempt_id = request.get("attempt_id")
        base_commit = request.get("base_commit")
        verified_tree = request.get("verified_tree")
        expected_commit = request.get("expected_commit")
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise BrokerError("run_id must be a canonical 32-character hexadecimal ID", code="invalid")
        if not isinstance(attempt_id, str) or not _RUN_ID.fullmatch(attempt_id):
            raise BrokerError("attempt_id must be a canonical 32-character hexadecimal ID", code="invalid")
        if not isinstance(base_commit, str) or not _COMMIT_SHA.fullmatch(base_commit):
            raise BrokerError("base_commit must be a full Git commit SHA", code="invalid")
        if not isinstance(verified_tree, str) or not _COMMIT_SHA.fullmatch(verified_tree):
            raise BrokerError("verified_tree must be a full Git tree SHA", code="invalid")
        patch = None
        if "expected_commit" in request:
            if (
                not isinstance(expected_commit, str)
                or not _COMMIT_SHA.fullmatch(expected_commit)
                or "patch_b64" in request
            ):
                raise BrokerError("receipt replay requires a full commit SHA and no patch", code="invalid")
        else:
            patch_b64 = request.get("patch_b64")
            if (
                not isinstance(patch_b64, str)
                or not patch_b64
                or len(patch_b64) > _MAX_LOCAL_PATCH_B64_CHARS
            ):
                raise BrokerError("candidate patch is missing or exceeds the transfer limit", code="invalid")
            try:
                patch = base64.b64decode(patch_b64, validate=True)
            except (ValueError, TypeError) as exc:
                raise BrokerError("candidate patch is not valid base64", code="invalid") from exc
            if not patch or len(patch) > _MAX_LOCAL_PATCH_BYTES or b"\0" in patch:
                raise BrokerError("candidate patch is empty or exceeds the 2 MiB limit", code="invalid")

        configured_workspace_root = self.config.workspace_root
        if configured_workspace_root is None:
            raise BrokerError("broker workspace_root is not configured for local Git publication", code="unavailable")
        workspace_root = configured_workspace_root.resolve(strict=True)
        root = root.resolve(strict=True)
        if root == workspace_root or not root.is_relative_to(workspace_root):
            raise BrokerError("local Git publication is limited to registered projects under the configured workspace root", code="forbidden")
        git = shutil.which("git", path=os.defpath)
        if git is None:
            raise BrokerError("Git CLI is unavailable on the broker host", code="unavailable")

        environment = {
            "PATH": os.defpath,
            "HOME": str(self._home),
            "TMPDIR": str(self.config.data_dir),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "LC_ALL": "C",
        }

        def git_run(
            arguments: list[str], *, env: dict[str, str] | None = None,
            timeout: int = 30, output_limit: int = 256 * 1024,
            input_data: bytes | None = None,
        ):
            argv = [
                git,
                "-c", f"safe.directory={root}",
                "-c", "core.hooksPath=/dev/null",
                "-c", "core.fsmonitor=false",
                "-c", "core.sparseCheckout=false",
                "-c", "core.attributesFile=/dev/null",
                "-c", "commit.gpgsign=false",
                "-C", str(root),
                *arguments,
            ]
            try:
                return run_bounded_process(
                    argv, cwd=root, environment=env or environment,
                    timeout_seconds=timeout, max_total_output_bytes=output_limit,
                    input=input_data,
                )
            except Exception as exc:  # noqa: BLE001 - typed broker refusal
                raise BrokerError(f"bounded Git operation failed: {exc}", code="git_failed") from exc

        def checked(
            arguments: list[str], *, env: dict[str, str] | None = None,
            output_limit: int = 256 * 1024,
        ) -> str:
            result = git_run(arguments, env=env, output_limit=output_limit)
            if result.returncode:
                detail = (result.stderr or result.stdout).strip()[:1000]
                raise BrokerError(
                    f"Git {arguments[0]} failed: {detail or 'no diagnostic output'}",
                    code="git_failed",
                )
            return result.stdout.strip()

        top = checked(["rev-parse", "--show-toplevel"])
        if Path(top).resolve(strict=True) != root:
            raise BrokerError("registered workspace is not the Git repository root", code="binding")
        common_dir_text = checked(["rev-parse", "--git-common-dir"])
        common_dir = Path(common_dir_text)
        if not common_dir.is_absolute():
            common_dir = root / common_dir
        common_dir = common_dir.resolve(strict=True)
        if common_dir != workspace_root and not common_dir.is_relative_to(workspace_root):
            raise BrokerError(
                "Git metadata directory escapes the configured workspace root",
                code="forbidden",
            )
        if not os.access(common_dir, os.R_OK | os.X_OK):
            raise BrokerError("broker cannot traverse the Git metadata directory", code="forbidden")
        for component in ("objects", "refs", "logs"):
            metadata_path = common_dir / component
            if (
                not metadata_path.is_dir()
                or not os.access(metadata_path, os.W_OK | os.X_OK)
            ):
                raise BrokerError(
                    "broker lacks Git metadata write ACLs; run "
                    "'sudo bash scripts/grant-git-publish-acl.sh <project-catalog>' once",
                    code="forbidden",
                )
        # The publish transaction verifies HEAD, which creates .git/HEAD.lock;
        # the common Git directory itself must be writable for that lock file.
        if not os.access(common_dir, os.W_OK | os.X_OK):
            raise BrokerError(
                "broker lacks Git metadata write ACLs; run "
                "'sudo bash scripts/grant-git-publish-acl.sh <project-catalog>' once",
                code="forbidden",
            )
        object_format = checked(["rev-parse", "--show-object-format"])
        if object_format not in {"sha1", "sha256"}:
            raise BrokerError("unsupported Git object format", code="unavailable")
        branch = f"mcp-lab/run-{run_id}-attempt-{attempt_id}"
        branch_ref = f"refs/heads/{branch}"

        def published_commit() -> str | None:
            # Inspect one ref snapshot. A symbolic alias, a prefix match or a
            # merge with the expected first parent is not our direct branch.
            # for-each-ref omits dangling symbolic refs, so detect them first.
            alias = git_run(["symbolic-ref", "--quiet", branch_ref])
            if alias.returncode != 1:
                raise BrokerError("local publication branch must not be a symbolic ref", code="conflict")
            fields = checked([
                "for-each-ref", "--format=%(refname) %(objectname) %(tree) %(parent) %(symref)", branch_ref,
            ]).split()
            if not fields:
                return None
            if len(fields) != 4 or fields[0] != branch_ref or fields[2:] != [verified_tree, base_commit]:
                raise BrokerError("the deterministic local branch already exists with different content", code="conflict")
            return fields[1]

        def receipt(status: str, commit: str) -> dict[str, Any]:
            return {
                "status": status, "workspace_id": workspace_id, "attempt_id": attempt_id,
                "branch": branch, "commit_sha": commit,
                "base_commit": base_commit, "tree_sha": verified_tree,
                "worktree_modified": False, "index_modified": False,
                "conflicts_checked": True,
            }

        current_head = checked(["rev-parse", "HEAD"])
        if current_head != base_commit:
            raise BrokerError(
                "workspace HEAD changed since verification; no local branch was created",
                code="conflict",
            )
        existing = published_commit()
        if existing is not None and (expected_commit is None or existing == expected_commit):
            return receipt("existing", existing)
        if patch is None:
            raise BrokerError("published local branch is missing or moved; no branch was created", code="conflict")

        from mcp_lab.workspace_files import WorkspaceFileError, _safe_relative_path

        with tempfile.TemporaryDirectory(prefix="git-publish-", dir=self.config.data_dir) as temporary:
            scratch = Path(temporary)
            patch_path = scratch / "candidate.patch"
            patch_path.write_bytes(patch)
            index_path = scratch / "candidate.index"
            index_environment = dict(environment, GIT_INDEX_FILE=str(index_path))
            checked(["read-tree", base_commit], env=index_environment)
            applied = git_run(
                ["apply", "--cached", "--binary", "--whitespace=nowarn", "--", str(patch_path)],
                env=index_environment, timeout=60, output_limit=64 * 1024,
            )
            if applied.returncode:
                detail = (applied.stderr or applied.stdout).strip()[:1000]
                raise BrokerError(
                    f"candidate patch does not apply to the verified base: {detail or 'no diagnostic output'}",
                    code="conflict",
                )
            names_result = git_run(
                ["diff", "--cached", "--name-only", "--no-renames", "-z"],
                env=index_environment, output_limit=256 * 1024,
            )
            if names_result.returncode:
                detail = (names_result.stderr or names_result.stdout).strip()[:1000]
                raise BrokerError(f"could not enumerate candidate paths: {detail}", code="git_failed")
            candidate_paths = [path for path in names_result.stdout.split("\0") if path]
            if not candidate_paths:
                raise BrokerError("candidate patch contains no file changes", code="invalid")
            if (
                len(candidate_paths) > 500
                or sum(len(path.encode("utf-8")) for path in candidate_paths) > 60_000
            ):
                raise BrokerError("candidate path list exceeds the local publication limit", code="invalid")
            for path in candidate_paths:
                try:
                    _safe_relative_path(path)
                except (ValueError, WorkspaceFileError) as exc:
                    raise BrokerError("candidate contains an unsafe repository path", code="invalid") from exc

            # Only regular files are publishable. Git symlinks and gitlinks
            # can alter host filesystem behavior when a user later checks out
            # the branch, so reject them before creating the ref.
            staged_result = git_run(
                ["ls-files", "--stage", "-z", "--", *[f":(literal){path}" for path in candidate_paths]],
                env=index_environment,
                output_limit=256 * 1024,
            )
            if staged_result.returncode:
                detail = (staged_result.stderr or staged_result.stdout).strip()[:1000]
                raise BrokerError(f"could not inspect candidate file modes: {detail}", code="git_failed")
            staged_paths: set[str] = set()
            for record in staged_result.stdout.split("\0"):
                if not record:
                    continue
                try:
                    metadata, path = record.split("\t", 1)
                    mode, blob_sha, stage_index = metadata.split(" ")
                except ValueError as exc:
                    raise BrokerError("Git returned an invalid staged file record", code="git_failed") from exc
                if stage_index != "0" or mode not in {"100644", "100755"}:
                    raise BrokerError("candidate contains a symlink, submodule or non-regular file", code="invalid")
                staged_paths.add(path)
            # Match candidate_paths: a rename is a deletion and an addition.
            deleted_result = git_run(
                ["diff", "--cached", "--no-renames", "--diff-filter=D", "--name-only", "-z"],
                env=index_environment,
                output_limit=256 * 1024,
            )
            if deleted_result.returncode:
                detail = (deleted_result.stderr or deleted_result.stdout).strip()[:1000]
                raise BrokerError(f"could not inspect deleted candidate paths: {detail}", code="git_failed")
            deleted_paths = {path for path in deleted_result.stdout.split("\0") if path}
            if set(candidate_paths) != staged_paths | deleted_paths:
                raise BrokerError("candidate contains an unsupported or unmerged Git entry", code="invalid")

            # Do not create a branch that would overwrite a dirty, untracked
            # or ignored user file when the operator later switches to it.
            # Include every ancestor: an untracked file named "a" conflicts
            # with a candidate addition at "a/b", even though the exact
            # candidate pathspec would not report that file.
            candidate_set = set(candidate_paths)
            conflict_paths = set(candidate_set)
            for path in candidate_set:
                parts = path.split("/")
                conflict_paths.update(
                    "/".join(parts[:index]) for index in range(1, len(parts))
                )
            pathspecs = [f":(literal){path}" for path in sorted(conflict_paths)]
            conflicts = git_run(
                [
                    "status", "--porcelain=v1", "-z", "--untracked-files=all",
                    "--ignored=matching", "--no-renames", "--", *pathspecs,
                ],
                output_limit=256 * 1024,
            )
            if conflicts.returncode:
                detail = (conflicts.stderr or conflicts.stdout).strip()[:1000]
                raise BrokerError(f"could not check local file conflicts: {detail}", code="git_failed")
            # Ancestor pathspecs also enumerate unrelated siblings. A sibling
            # cannot be overwritten by checking out this candidate. Retain
            # exact, ancestor and descendant conflicts, including ignored
            # directory records. Disabling rename detection makes every
            # porcelain -z record a single path (both rename ends are checked).
            for record in conflicts.stdout.split("\0"):
                if not record:
                    continue
                if len(record) < 4 or record[2] != " ":
                    raise BrokerError("invalid Git status record", code="git_failed")
                changed = record[3:].rstrip("/")
                if not changed:
                    raise BrokerError("invalid Git status path", code="git_failed")
                parts = changed.split("/")
                if changed in conflict_paths or any(
                    "/".join(parts[:index]) in candidate_set
                    for index in range(1, len(parts))
                ):
                    raise BrokerError(
                        "candidate paths overlap existing dirty, untracked or ignored user files; no local branch was created",
                        code="conflict",
                    )

            tree = checked(["write-tree"], env=index_environment)
            if tree != verified_tree:
                raise BrokerError("candidate tree does not match the independently verified tree", code="binding")
            if checked(["rev-parse", "HEAD"]) != base_commit:
                raise BrokerError("workspace HEAD changed during publication; no local branch was created", code="conflict")

            message = (
                f"MCP Lab verified run {run_id}\n\n"
                f"MCP-Lab-Run: {run_id}\n"
                f"MCP-Lab-Attempt: {attempt_id}\n"
                f"MCP-Lab-Base: {base_commit}\n"
                f"MCP-Lab-Tree: {verified_tree}\n"
            )
            commit_environment = dict(
                environment,
                GIT_AUTHOR_NAME="MCP Lab",
                GIT_AUTHOR_EMAIL="mcp-lab@localhost",
                GIT_COMMITTER_NAME="MCP Lab",
                GIT_COMMITTER_EMAIL="mcp-lab@localhost",
            )
            commit = checked(
                ["commit-tree", tree, "-p", base_commit, "-m", message],
                env=commit_environment,
            )
            # Verify the source HEAD and create the new branch in one Git ref
            # transaction. A plain HEAD check followed by update-ref leaves a
            # race in which another process can advance HEAD between the two.
            # Recheck after staging, since some Git versions can replace a
            # dangling symbolic ref even with no-deref.
            alias = git_run(["symbolic-ref", "--quiet", branch_ref])
            if alias.returncode != 1:
                raise BrokerError("local publication branch must not be a symbolic ref", code="conflict")
            transaction = (
                f"start\n"
                f"verify HEAD {base_commit}\n"
                "option no-deref\n"
                f"create {branch_ref} {commit}\n"
                "prepare\n"
                "commit\n"
            ).encode("ascii")
            updated = git_run(
                ["update-ref", "--stdin", "-m", f"MCP Lab verified run {run_id} attempt {attempt_id}"],
                input_data=transaction,
            )
            if updated.returncode:
                detail = (updated.stderr or updated.stdout).strip()[:1000]
                if "HEAD" in detail and "expected" in detail:
                    raise BrokerError(
                        "workspace HEAD changed during publication; no local branch was created",
                        code="conflict",
                    )
                # A concurrent identical request may have won the ref race.
                raced = published_commit()
                if raced is not None and checked(["rev-parse", "HEAD"]) == base_commit:
                    return receipt("existing", raced)
                raise BrokerError(f"could not create the local publication branch: {detail}", code="conflict")

            if published_commit() != commit:
                raise BrokerError("local branch receipt failed its post-write verification", code="error")
            return receipt("created", commit)

    def _merge_workspace_branch(self, request: dict[str, Any]) -> dict[str, Any]:
        """Create one merge branch in the target repository; never touch a worktree."""
        if request.get("confirmed") is not True:
            raise BrokerError("merge apply requires explicit confirmation", code="forbidden")
        from mcp_lab.project_git import (
            ProjectGitError, _branch_name, _compute_merge, _fetch_pair, _sha,
        )

        plan_id = request.get("plan_id")
        if not isinstance(plan_id, str) or not _RUN_ID.fullmatch(plan_id):
            raise BrokerError("plan_id must be a canonical 32-character hexadecimal ID", code="invalid")
        target_id, target_root = self._require_workspace(request.get("target_workspace_id"))
        source_id, source_root = self._require_workspace(request.get("source_workspace_id"))
        configured_workspace_root = self.config.workspace_root
        if configured_workspace_root is None:
            raise BrokerError("broker workspace_root is not configured for Git merges", code="unavailable")
        workspace_root = configured_workspace_root.resolve(strict=True)
        for root in (target_root, source_root):
            root = root.resolve(strict=True)
            if root == workspace_root or not root.is_relative_to(workspace_root):
                raise BrokerError(
                    "Git merges are limited to registered projects under the configured workspace root",
                    code="forbidden",
                )
        target_branch = str(request.get("target_branch") or "HEAD")
        source_branch = str(request.get("source_branch") or "HEAD")
        target_branch = "HEAD" if target_branch == "HEAD" else _branch_name(target_branch, "target branch")
        source_branch = "HEAD" if source_branch == "HEAD" else _branch_name(source_branch, "source branch")

        def observe(root: Path, branch: str) -> str:
            reference = "HEAD" if branch == "HEAD" else f"refs/heads/{branch}"
            try:
                return _sha(self._git_checked(root, "show-ref", "--verify", "--hash", reference))
            except ProjectGitError as exc:
                raise BrokerError(str(exc), code="conflict") from exc

        expected_target_head = str(request.get("target_head") or "")
        expected_source_head = str(request.get("source_head") or "")
        if observe(target_root, target_branch) != expected_target_head:
            raise BrokerError("target HEAD changed since the merge plan; no branch was created", code="conflict")
        if observe(source_root, source_branch) != expected_source_head:
            raise BrokerError("source HEAD changed since the merge plan; no branch was created", code="conflict")

        branch = request.get("branch")
        branch = (
            _branch_name(str(branch), "result branch") if isinstance(branch, str) and branch
            else f"mcp-lab/merge-{plan_id[:12]}"
        )
        branch_ref = f"refs/heads/{branch}"
        destination = request.get("destination")
        strategy = str(request.get("strategy") or "refuse")
        expected_tree = str(request.get("result_tree") or "")

        with tempfile.TemporaryDirectory(prefix="git-merge-", dir=self.config.data_dir) as temporary:
            scratch = Path(temporary) / "repo"
            scratch.mkdir()
            _fetch_pair(scratch, target_root, target_branch, source_root, source_branch)
            computed = _compute_merge(
                scratch, target_branch=target_branch, source_branch=source_branch,
                destination=destination, strategy=strategy, source_head=expected_source_head,
                target_head=expected_target_head,
            )
            if computed["tree"] != expected_tree:
                raise BrokerError("recomputed merge tree does not match the planned tree", code="conflict")
            if computed["conflicts"] and strategy == "refuse":
                raise BrokerError(
                    "merge conflicts remain and the plan strategy is refuse", code="conflict",
                )
            commit_environment = dict(
                self._git_environment(),
                GIT_AUTHOR_NAME="MCP Lab", GIT_AUTHOR_EMAIL="mcp-lab@localhost",
                GIT_COMMITTER_NAME="MCP Lab", GIT_COMMITTER_EMAIL="mcp-lab@localhost",
                GIT_AUTHOR_DATE=self._plan_date(plan_id), GIT_COMMITTER_DATE=self._plan_date(plan_id),
            )
            commit = self._git_checked(
                scratch, "commit-tree", computed["tree"],
                "-p", expected_target_head, "-p", expected_source_head,
                "-m", f"MCP Lab merge {plan_id}", environment=commit_environment,
            )
            self._git_checked(scratch, "update-ref", "refs/heads/result", commit)
            self._git_checked(target_root, "fetch", "--no-tags", "--no-write-fetch-head",
                              str(scratch), "refs/heads/result")
            target_ref = "HEAD" if target_branch == "HEAD" else f"refs/heads/{target_branch}"
            source_ref = "HEAD" if source_branch == "HEAD" else f"refs/heads/{source_branch}"
            # Older Git versions can replace a dangling symref even with no-deref.
            alias = self._git_run(target_root, ["symbolic-ref", "--quiet", branch_ref])
            if alias.returncode != 1:
                raise BrokerError("result branch must not be a symbolic ref", code="conflict")
            checks = f"verify {target_ref} {expected_target_head}\n"
            if target_root == source_root:
                # A transaction cannot verify HEAD and its referent twice.
                distinct = source_ref != target_ref
                if distinct and expected_target_head == expected_source_head:
                    names = self._git_checked(
                        target_root, "rev-parse", "--symbolic-full-name", target_ref, source_ref,
                    ).splitlines()
                    if len(names) != 2:
                        raise BrokerError("could not resolve merge refs", code="conflict")
                    distinct = names[0] != names[1]
                if distinct:
                    checks += f"verify {source_ref} {expected_source_head}\n"
            # Git cannot lock two repositories together. Recheck the other
            # source after the potentially long computation and transfer.
            elif observe(source_root, source_branch) != expected_source_head:
                raise BrokerError("source HEAD changed during merge; no branch was created", code="conflict")
            transaction = (
                f"start\n{checks}"
                "option no-deref\n"
                f"create {branch_ref} {commit}\n"
                "prepare\ncommit\n"
            ).encode("ascii")
            updated = self._git_run(target_root, ["update-ref", "--stdin", "-m", f"MCP Lab merge {plan_id}"],
                                    input_data=transaction)
            status = "created"
            if updated.returncode:
                detail = (updated.stderr or updated.stdout).strip()[:1000]
                # A lost response after a successful transaction may be retried.
                # Accept only the identical deterministic commit and unchanged
                # target ref, verified together; never overwrite another branch.
                if branch_ref != target_ref:
                    verification = (
                        f"start\n{checks}"
                        f"verify {branch_ref} {commit}\n"
                        "prepare\ncommit\n"
                    ).encode("ascii")
                    observed = self._git_run(target_root, ["update-ref", "--stdin"],
                                             input_data=verification)
                    if observed.returncode == 0:
                        status = "existing"
                if status != "existing":
                    if "already exists" in detail:
                        raise BrokerError(f"result branch {branch} already exists; it was not overwritten", code="conflict")
                    raise BrokerError(f"could not create the merge branch: {detail}", code="conflict")
            written = self._git_checked(
                target_root, "--no-replace-objects", "for-each-ref", "--count=2",
                "--format=%(refname)%09%(symref)%09%(objectname)%09%(tree)%09%(parent)", branch_ref,
            )
            parents = " ".join(dict.fromkeys((expected_target_head, expected_source_head)))
            if written.split("\t") != [branch_ref, "", commit, expected_tree, parents]:
                raise BrokerError("merge branch failed its post-write verification", code="error")
            return {
                "status": status, "plan_id": plan_id,
                "target_workspace_id": target_id, "source_workspace_id": source_id,
                "branch": branch, "commit_sha": commit, "tree_sha": expected_tree,
                "target_head": expected_target_head, "source_head": expected_source_head,
                "conflicts": computed["conflicts"], "resolved": computed["resolved"],
                "worktree_modified": False, "index_modified": False,
            }

    @staticmethod
    def _plan_date(plan_id: str) -> str:
        # Deterministic merge commits: the same plan always reproduces the same
        # commit, so a repeated apply is idempotent.
        return "2026-01-01T00:00:00+00:00"

    def _git_environment(self) -> dict[str, str]:
        from mcp_lab._process import git_environment
        from mcp_lab.state import private_state_dir

        return git_environment(private_state_dir())

    def _git_checked(self, root: Path, *arguments: str, environment: dict[str, str] | None = None) -> str:
        result = self._git_run(root, list(arguments), environment=environment)
        if result.returncode:
            from mcp_lab.project_git import ProjectGitError

            detail = (result.stderr or result.stdout).strip()[:1000]
            raise ProjectGitError(f"Git {arguments[0]} failed: {detail or 'no diagnostic output'}")
        return result.stdout.strip()

    def _git_run(
        self, root: Path, arguments: list[str],
        *, environment: dict[str, str] | None = None,
        input_data: bytes | None = None, timeout: int = 120,
    ):
        from mcp_lab._process import git_environment
        from mcp_lab.state import private_state_dir

        executable = shutil.which("git", path=os.defpath)
        if executable is None:
            raise BrokerError("Git CLI is unavailable on the broker host", code="unavailable")
        argv = [
            executable,
            "-c", f"safe.directory={root}",
            "-c", "core.hooksPath=/dev/null",
            "-c", "core.fsmonitor=false",
            "-c", "core.attributesFile=/dev/null",
            "-c", "commit.gpgsign=false",
            "-C", str(root),
            *arguments,
        ]
        try:
            return run_bounded_process(
                argv, cwd=root,
                environment=environment or git_environment(private_state_dir()),
                timeout_seconds=timeout, max_total_output_bytes=512 * 1024,
                input=input_data,
            )
        except Exception as exc:  # noqa: BLE001 - typed broker refusal
            raise BrokerError(f"bounded Git operation failed: {exc}", code="git_failed") from exc

    def _dispatch(self, operation: str, request: dict[str, Any]) -> dict[str, Any]:
        if operation == "health":
            return self.capacity()
        if operation == "workspace.git.merge":
            return self._merge_workspace_branch(request)
        if operation == "workspace.git.publish":
            return self._publish_workspace_branch(request)
        if operation in {"worker.status", "worker.result", "worker.cancel"}:
            worker = self._locate(request)
            if operation == "worker.cancel":
                return self._cancel_worker(worker)
            if operation == "worker.status":
                # State and exit code form one lifecycle receipt.
                with worker.lock:
                    return {"worker_id": worker.worker_id, "state": worker.state, "exit_code": worker.exit_code}
            return self._result_payload(worker)
        raise BrokerError("unknown operation")

    def _locate(self, request: dict[str, Any]) -> _Worker:
        worker_id = request.get("worker_id")
        key = request.get("idempotency_key")
        with self._lock:
            if isinstance(worker_id, str) and worker_id in self._workers:
                return self._workers[worker_id]
            if isinstance(key, str):
                # A retry with the same key supersedes earlier terminal workers;
                # prefer the live one so status/result/cancel never hit a dead
                # record while a replacement is running.
                fallback: _Worker | None = None
                for worker in self._workers.values():
                    if worker.idempotency_key == key:
                        if worker.state not in _TERMINAL_STATES:
                            return worker
                        fallback = worker
                if fallback is not None:
                    return fallback
        raise BrokerError("no such worker", code="not_found")

    def _prune_terminal_workers(self) -> None:
        """Evict terminal workers beyond bounded retention, consumed results first."""
        terminal = []
        for wid, worker in self._workers.items():
            with worker.lock:
                # A cancel acknowledgement is provisional until the launcher
                # returns an exit code (or records a terminal launch failure).
                if worker.state in _TERMINAL_STATES and not (
                    worker.state == "cancelled" and worker.exit_code is None
                ):
                    terminal.append((not worker.result_retrieved, worker.started_at, wid))
        excess = len(terminal) - _MAX_RETAINED_TERMINAL_WORKERS
        if excess <= 0:
            return
        # Evict already-consumed results first, then the oldest unretrieved.
        terminal.sort(key=lambda item: item[:2])
        for _, _, wid in terminal[:excess]:
            del self._workers[wid]

    def _result_payload(self, worker: _Worker) -> dict[str, Any]:
        with worker.lock:
            state, exit_code = worker.state, worker.exit_code
            if state in _TERMINAL_STATES and not (state == "cancelled" and exit_code is None):
                worker.result_retrieved = True
            return {
                "worker_id": worker.worker_id,
                "state": state,
                "exit_code": exit_code,
                "stdout": worker.stdout[:_MAX_RESULT_BYTES],
                "stderr": worker.stderr[:_MAX_RESULT_BYTES],
            }

    def _cancel_worker(self, worker: _Worker) -> dict[str, Any]:
        with worker.lock:
            if worker.state in _TERMINAL_STATES:
                return {"worker_id": worker.worker_id, "state": worker.state, "cancelled": False}
            previous = worker.state
            worker.state = "cancelled"
        try:
            self._remove_container(worker.container)
        except Exception:
            # The container may still be running; restore the state so a retry
            # can actually cancel it. A worker that already completed (exit
            # code set by the completion path) stays cancelled.
            with worker.lock:
                if worker.state == "cancelled" and worker.exit_code is None:
                    worker.state = previous
            raise
        return {"worker_id": worker.worker_id, "state": "cancelled", "cancelled": True}

    def _start_worker(self, request: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        """Return the existing wire result and an optional private audit detail."""
        from mcp_lab import docker_worker

        key = _bounded_text(request.get("idempotency_key"), name="idempotency_key", limit=128)
        argv = _validate_argv(request.get("argv"))
        image = _validate_image(request.get("image"), self.config.image_allowlist)
        limits = _validate_limits(request.get("limits"), self.config)
        expected_tree = request.get("expected_tree")
        if not isinstance(expected_tree, str) or not _COMMIT_SHA.fullmatch(expected_tree):
            raise BrokerError(
                "expected_tree must be the full SHA of the tree verified for "
                "this execution attempt",
                code="binding")
        workspace_id, workspace_root = self._require_workspace(request.get("workspace_id"))
        checkout = _confine(request.get("checkout"), self.config.execution_root, name="checkout")
        inputs = _validate_inputs(request.get("inputs"), self.config.execution_root)
        digest = _digest(request)
        # Provenance binding: the checkout must belong to the registered
        # workspace object store and match the tree verified for this
        # attempt, verified before anything is recorded.
        _verify_checkout_binding(checkout, workspace_root, expected_tree)

        # The idempotency check, the aggregate reservation, the intent
        # recording and the worker registration are atomic under the service
        # lock, so two concurrent starts sharing a key can never both launch
        # and parallel starts can never jointly oversubscribe the budgets.
        with self._lock:
            existing = self._store.find_intent(key, digest)
            if existing is None and self._store.find_intent_by_key(key) is not None:
                # A key reused for a different payload is refused: the key is
                # the attempt identity, not a free-form label.
                raise BrokerError("the idempotency key was already used for a different request")
            if existing is not None:
                state = existing["state"]
                if state == "running":
                    return {"worker_id": existing["worker_id"], "state": "running", "duplicate": True}, None
                if state == "done":
                    return {
                        "worker_id": existing["worker_id"], "state": "done", "duplicate": True,
                        "exit_code": existing["exit_code"],
                        "stdout": existing["result_stdout"] or "",
                        "stderr": existing["result_stderr"] or "",
                    }, None
                # A terminal non-done intent with the same key is an explicit
                # retry: re-launch sequentially below.
            worker = _Worker(
                worker_id=secrets.token_hex(16), idempotency_key=key, request_digest=digest,
                container=f"mcp-lab-broker-{secrets.token_hex(8)}", workspace_id=workspace_id,
                image=image,
            )
            # Independent aggregate admission: the validated budget is
            # reserved before any intent is recorded, so an over-budget
            # request is refused without leaving state behind and the broker
            # protects itself even against an unbounded coordinator.
            refusal, refusal_type = self._store.try_reserve(
                worker.worker_id,
                cpus=float(limits["cpus"]),
                memory_bytes=int(limits["memory_bytes"]),
                pids=int(limits["pids_limit"]),
                max_concurrent_workers=self.config.max_concurrent_workers,
                max_total_cpus=self.config.max_total_cpus,
                max_total_memory_bytes=self.config.max_total_memory_bytes,
                max_total_pids=self.config.max_total_pids,
                host_memory_headroom=self._host_memory_headroom(),
            )
            if refusal is not None:
                # Distinguish between impossible requests (hard failure) and
                # temporary shortages (retryable). The caller can then decide
                # whether to retry or fail immediately.
                code = "resource_impossible" if refusal_type == "impossible" else "admission"
                raise BrokerError(refusal, code=code)
            try:
                # Fail closed: the intent is persisted before the container is
                # created, so a crash mid-launch is recoverable and a
                # duplicate start is visible.
                self._store.record_intent(worker)
            except Exception:
                self._store.release(worker.worker_id)
                raise
            self._workers[worker.worker_id] = worker
            self._prune_terminal_workers()

        variables = {name: str(path) for name, path in inputs.items()}
        staged: Path | None = None
        # The worker inputs bind source must be resolvable by the rootless
        # daemon, so it lives under the daemon-readable staging root rather
        # than the owner-only private Broker home.
        inputs_dir = self._staging_root / f"inputs-{worker.worker_id}"
        try:
            inputs_dir.mkdir(mode=0o700, exist_ok=True)
            self._make_stage_tree_daemon_readable(inputs_dir)
            # TOCTOU closure: the worker bind mount never observes the
            # coordinator-owned staging directory again. The checkout is
            # copied into broker-private storage and the copy's pinned Git
            # state (HEAD, tree, working status) must equal the original
            # read at staging time, so substituted content fails closed.
            staged, staged_head = self._stage_checkout(checkout, worker.worker_id, expected_tree)
            launch_started_ns = time.monotonic_ns()
            result = docker_worker.launch(
                image, argv, staged, self._home, variables,
                memory_bytes=limits["memory_bytes"], cpus=limits["cpus"],
                timeout_seconds=limits["timeout_seconds"],
                pids_limit=limits["pids_limit"],
                docker_host=self.config.docker_endpoint, container=worker.container,
                rootless=self._rootless, rootless_user=self.config.rootless_worker_user,
                rootless_groups=self.config.rootless_worker_groups,
                inputs_dir=inputs_dir,
            )
            launcher_elapsed_ms = (time.monotonic_ns() - launch_started_ns) / 1_000_000
        except Exception as exc:  # noqa: BLE001 - launch failure is a failed worker
            with worker.lock:
                worker.state = "failed"
                worker.exit_code = None
                worker.stderr = f"{type(exc).__name__}: {exc}"
            self._store.finish_intent(worker)
            raise BrokerError(f"worker launch failed: {exc}", code="launch") from exc
        finally:
            import shutil

            if staged is not None:
                shutil.rmtree(staged, ignore_errors=True)
            shutil.rmtree(inputs_dir, ignore_errors=True)
            # The budget is held only while the worker runs; completion,
            # launch failure, cancellation and timeout all release it exactly
            # once (a repeated release is a safe no-op).
            self._store.release(worker.worker_id)

        with worker.lock:
            if worker.state != "cancelled":
                worker.state = "done" if result.returncode == 0 else "failed"
            worker.exit_code = result.returncode
            worker.stdout = result.stdout
            worker.stderr = result.stderr
        self._store.finish_intent(worker)
        # The retry succeeded; its terminal predecessors are now superseded
        # and can be dropped so the registry cannot grow without bound.
        with self._lock:
            for old_id in [
                wid for wid, old in self._workers.items()
                if wid != worker.worker_id and old.idempotency_key == key
                and old.state in _TERMINAL_STATES
            ]:
                del self._workers[old_id]
        payload = self._result_payload(worker)
        if payload["state"] == "cancelled":
            return payload, None
        # Unlike the request duration in the audit row, this interval excludes
        # Broker admission, staging and persistence. It includes the Docker
        # launcher setup and cleanup, not just container execution. The limits
        # were passed to the launcher; they do not measure actual resource use.
        return payload, json.dumps({
            "kind": "worker_launcher_baseline",
            "worker_id": worker.worker_id,
            "staged_head": staged_head,
            "staged_tree": expected_tree,
            "limits": limits,
            "launcher_elapsed_ms": launcher_elapsed_ms,
            "state": payload["state"],
            "exit_code": payload["exit_code"],
        }, separators=(",", ":"), allow_nan=False)

    def _copy_stage_file(self, source: str, destination: str) -> str:
        """Copy one regular file and grant only daemon/Worker group read access."""
        import shutil

        shutil.copy2(source, destination)
        path = Path(destination)
        info = path.stat(follow_symlinks=False)
        os.chown(path, -1, self._staging_gid)
        mode = stat.S_IMODE(info.st_mode) | stat.S_IRUSR | stat.S_IRGRP
        if mode & stat.S_IXUSR:
            mode |= stat.S_IXGRP
        mode &= ~stat.S_IWGRP
        os.chmod(path, mode)
        return destination

    def _make_stage_tree_daemon_readable(self, root: Path) -> None:
        """Make the frozen stage traversable by rootless dockerd without write access."""
        for current, _directories, _files in os.walk(root, topdown=False, followlinks=False):
            path = Path(current)
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode):
                continue
            os.chown(path, -1, self._staging_gid)
            mode = (
                stat.S_IMODE(info.st_mode)
                | stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR
                | stat.S_IRGRP | stat.S_IXGRP | stat.S_ISGID
            ) & ~stat.S_IWGRP
            os.chmod(path, mode)

    def _stage_checkout(self, checkout: Path, worker_id: str, expected_tree: str) -> tuple[Path, str]:
        """Copy the verified checkout into a private, daemon-readable staging tree.

        Broker and Worker share the same mapped UID/GID. The Docker daemon
        needs group-only traversal/read access to resolve the host bind source;
        it receives no write access. The private Broker home remains 0700.
        """
        import shutil

        stage_root = self._staging_root
        destination = stage_root / worker_id
        # Claim the name before cleanup can run: never reuse or remove a
        # pre-existing stage (even a dangling symlink).
        destination.mkdir(mode=0o700)
        try:
            shutil.copytree(
                checkout, destination, symlinks=True, copy_function=self._copy_stage_file,
                dirs_exist_ok=True,
            )
            self._make_stage_tree_daemon_readable(destination)
            copied_state = _checkout_git_state(destination)
            original_state = _checkout_git_state(checkout)
            if copied_state != original_state:
                raise BrokerError(
                    "the worker checkout changed during staging and was refused",
                    code="binding")
            copied_head, copied_tree, copied_status = copied_state
            if copied_tree != expected_tree:
                raise BrokerError(
                    "the staged copy does not match the tree verified for this attempt",
                    code="binding")
            _require_staged_only_differences(copied_status)
        except BaseException:
            shutil.rmtree(destination, ignore_errors=True)
            raise
        return destination, copied_head


_IPC_FRAME_TIMEOUT_SECONDS = 10.0


class BrokerServer:
    """Threaded Unix Domain Socket server: one bounded connection per client."""

    def __init__(self, service: BrokerService, config: BrokerConfig):
        self._service = service
        self._config = config
        self._socket: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._connections = 0
        self._connections_lock = threading.Lock()
        self._running = threading.Event()

    def start(self) -> None:
        path = self._config.socket_path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.exists() or path.is_symlink():
            path.unlink()
        from mcp_lab.resources import controller_fd_slots
        self._fd_slots = controller_fd_slots()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        # Owner read/write only: access is gated at the OS level before any
        # request is read, and SO_PEERCRED identifies the client inside.
        os.chmod(path, 0o600)
        listener.listen(self._connection_capacity())
        self._socket = listener
        self._running.set()
        thread = threading.Thread(target=self._accept_loop, name="mcp-lab-broker", daemon=True)
        self._accept_thread = thread
        thread.start()

    def _connection_capacity(self) -> int:
        if self._config.max_connections is not None:
            return min(self._config.max_connections, self._fd_slots + _CONTROL_CONNECTION_RESERVE)
        # One handler per ordinary Worker plus a reserve for health/cancel.
        # This follows the PID budget rather than a fixed Worker count.
        return min(self._fd_slots, max(1, self._config.max_total_pids // RUN_PIDS_LIMIT)) + _CONTROL_CONNECTION_RESERVE

    def _accept_loop(self) -> None:
        while self._running.is_set():
            try:
                connection, _ = self._socket.accept()
            except OSError:
                break
            # Bound concurrent peers: every connection holds a thread, so an
            # unbounded accept loop would grow the broker without limit.
            with self._connections_lock:
                if not self._running.is_set():
                    connection.close()
                    break
                if self._connections >= self._connection_capacity():
                    self._respond(
                        connection,
                        {"ok": False, "error": {"code": "admission", "message": "broker is busy"}},
                    )
                    connection.close()
                    continue
                self._connections += 1
                handler = threading.Thread(
                    target=self._handle_connection, args=(connection,),
                    name="mcp-lab-broker-conn", daemon=True,
                )
                try:
                    handler.start()
                except RuntimeError:
                    # Thread exhaustion must not leak a socket or stop admission.
                    self._connections -= 1
                    connection.close()

    def _peer_identity(self, connection: socket.socket) -> tuple[int | None, int | None]:
        try:
            packed = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            pid, uid, _gid = struct.unpack("3i", packed)
            return uid, pid
        except OSError:
            return None, None

    def _handle_connection(self, connection: socket.socket) -> None:
        uid, pid = self._peer_identity(connection)
        buffer = b""
        deadline = time.monotonic() + _IPC_FRAME_TIMEOUT_SECONDS
        try:
            with connection:
                while self._running.is_set():
                    # Bound the entire frame, not just individual reads: slow
                    # peers must not retain an admission slot indefinitely.
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    connection.settimeout(remaining)
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    buffer += chunk
                    # A completed request may legitimately run for much longer
                    # than the receive deadline. Bound only socket I/O.
                    connection.settimeout(_IPC_FRAME_TIMEOUT_SECONDS)
                    # Bound the incomplete buffer before parsing: a peer that
                    # never sends a newline must not grow memory unboundedly.
                    if b"\n" not in buffer and len(buffer) > _MAX_LINE:
                        self._respond(connection, {"ok": False, "error": {"code": "denied", "message": "request too large"}})
                        break
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        if not line.strip():
                            continue
                        if len(line) > _MAX_LINE:
                            self._respond(connection, {"ok": False, "error": {"code": "denied", "message": "request too large"}})
                            continue
                        self._respond(connection, self._process_line(line, uid, pid))
                        deadline = time.monotonic() + _IPC_FRAME_TIMEOUT_SECONDS
        except OSError:
            pass
        finally:
            with self._connections_lock:
                self._connections -= 1

    def _process_line(self, line: bytes, uid: int | None, pid: int | None) -> dict[str, Any]:
        try:
            request = json.loads(line)
        except ValueError:
            return {"ok": False, "error": {"code": "invalid", "message": "request is not valid JSON"}}
        if not isinstance(request, dict):
            return {"ok": False, "error": {"code": "invalid", "message": "request must be a JSON object"}}
        try:
            return {"ok": True, "result": self._service.handle(request, peer_uid=uid, peer_pid=pid)}
        except BrokerError as exc:
            return {"ok": False, "error": {"code": exc.code, "message": str(exc)}}

    def _respond(self, connection: socket.socket, payload: dict[str, Any]) -> None:
        try:
            connection.sendall((json.dumps(payload, separators=(",", ":")) + "\n").encode())
        except OSError:
            pass

    def stop(self) -> None:
        with self._connections_lock:
            self._running.clear()
        listener = self._socket
        if listener is not None:
            try:
                listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                listener.close()
            except OSError:
                pass
            try:
                self._config.socket_path.unlink()
            except OSError:
                pass
        accept_thread = self._accept_thread
        if accept_thread is not None and accept_thread is not threading.current_thread():
            accept_thread.join(timeout=1.0)


class BrokerClient:
    """Synchronous client used by the Core over the broker socket."""

    def __init__(self, socket_path: Path, *, timeout: float | None = None):
        self._path = str(socket_path)
        self._timeout = timeout

    def call(self, request: dict[str, Any]) -> dict[str, Any]:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            if self._timeout is not None:
                connection.settimeout(self._timeout)
            connection.connect(self._path)
            encoded = (json.dumps(request, separators=(",", ":")) + "\n").encode()
            if len(encoded) > _MAX_LINE:
                raise BrokerError("broker request too large", code="invalid")
            connection.sendall(encoded)
            buffer = b""
            while b"\n" not in buffer:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                buffer += chunk
                if len(buffer) > _MAX_LINE:
                    raise BrokerError("broker response too large", code="error")
        except TimeoutError as exc:
            # A configured deadline must fail as a bounded broker error rather
            # than blocking the coordinator forever on a stalled peer.
            raise BrokerError("the broker did not respond within the deadline", code="timeout") from exc
        finally:
            connection.close()
        if not buffer.strip():
            raise BrokerError("broker closed the connection without a response", code="error")
        try:
            payload = json.loads(buffer)
        except ValueError as exc:
            # A truncated or non-JSON broker reply is a protocol error, not a
            # crash: map it to BrokerError so every caller sees one error type.
            raise BrokerError("broker sent an invalid JSON response", code="error") from exc
        if payload.get("ok"):
            return payload.get("result") or {}
        error = payload.get("error") or {}
        raise BrokerError(str(error.get("message", "broker error")), code=str(error.get("code", "error")))


def broker_socket_from_environment() -> Path | None:
    """The broker endpoint the Core connects to, when one is configured."""
    value = os.environ.get("MCP_LAB_BROKER_SOCKET")
    return Path(value) if value else None


def advisory_capacity(host_capacity: int, *, timeout: float = 1.0) -> tuple[dict[str, Any] | None, int]:
    """Lazily query broker capacity and combine it with the host budget.

    Returns ``(broker_capacity, effective_worker_capacity)``. The effective
    capacity is the minimum of the host and broker constraints; when the broker
    is unconfigured or unreachable, fall back to host capacity alone. The broker
    remains the final admission authority at dispatch time.
    """
    broker_capacity: dict[str, Any] | None = None
    broker_effective: int | None = None
    try:
        broker_capacity = query_broker_capacity(timeout=timeout)
        if broker_capacity is not None:
            broker_effective = broker_capacity.get("effective_worker_slots")
    except (OSError, ValueError):
        pass
    if broker_effective is not None:
        return broker_capacity, min(host_capacity, broker_effective)
    return broker_capacity, host_capacity


def query_broker_capacity(*, timeout: float = 5.0) -> dict[str, Any] | None:
    """Query the broker for its current capacity snapshot over the Unix socket.

    Returns the broker's capacity dict (status, current, limits, available,
    effective_worker_slots) or ``None`` when the broker socket is not configured
    or the broker is unreachable. The coordinator uses this to synchronize
    dispatch decisions with the broker's actual admission state. The broker
    remains the final admission authority; this is a best-effort advisory.
    """
    socket_path = broker_socket_from_environment()
    if socket_path is None:
        return None
    try:
        client = BrokerClient(socket_path, timeout=timeout)
        return client.call({"operation": "health"})
    except (OSError, BrokerError, TimeoutError):
        return None
