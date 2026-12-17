"""Persist and verify local development attempts on a recorded Git base."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
import threading
import uuid
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Iterator

from mcp_lab import run_store
from mcp_lab._process import ProcessResult, git_environment, run_bounded_process
from mcp_lab.git import run_git as _git
from mcp_lab.projects import catalog_git_paths
from mcp_lab.resources import (
    RUN_CPUS,
    RUN_DISK_BYTES,
    RUN_MEMORY_BYTES,
    RUN_PIDS_LIMIT,
    ResourceReport,
    cpu_budget,
    report,
)
from mcp_lab.state import (
    WORKFLOW_SCRATCH, StateBusy, _assert_owned_private, guarded_operation, maintenance_lock,
    private_state_dir, remove_workflow_scratch, resolve_workspace,
)

_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_MAX_PATCH = 2 * 1024 * 1024
_MAX_ATTEMPTS = 3
_BEADS_RECHECK_SECONDS = 30
# Bounded window during which a freshly dispatched run's reservation is
# subtracted from a resource report that cannot yet reflect its container.
_REPORT_LAG_SECONDS = 5.0
# Broker admission refusal retry interval: defer the run and retry after this
# bounded backoff instead of consuming an attempt on a refused admission.
_ADMISSION_RETRY_SECONDS = 10
# Resource shortages are not failed attempts. Retry at a bounded interval
# until resources return or the operator cancels the queued task.
_MAX_ADMISSION_BACKOFF_SECONDS = 60
# A backup, restore or store migration holds the registry maintenance barrier for
# its whole duration. The queue waits and retries rather than treating that as fatal.
_BUSY_RETRY_SECONDS = 1.0
# A one-shot worker gives up after this many busy waits instead of spinning.
_BUSY_RETRY_LIMIT = 30
_SHELLS = {"ash", "bash", "dash", "fish", "ksh", "sh", "tcsh", "zsh"}


def _write(path: Path, content: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
            temporary.replace(path)
            _sync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _save(directory: Path, run: dict[str, Any]) -> None:
    run_store.save(run)


def _directory(run_id: str, *, read_only_state: Path | None = None) -> Path:
    if not run_store.RUN_ID.fullmatch(run_id):
        raise ValueError("invalid run ID")
    runs = (read_only_state if read_only_state is not None else private_state_dir()) / "runs"
    if read_only_state is None:
        runs.mkdir(mode=0o700, exist_ok=True)
    directory = runs / run_id
    for path in (runs, directory):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("invalid local run directory")
        if info.st_uid != os.getuid():
            raise PermissionError("local run directory must be owner-only")
        mode = stat.S_IMODE(info.st_mode)
        if read_only_state is not None:
            if mode & 0o077:
                raise PermissionError("local run directory must be owner-only")
        elif mode != 0o700:
            # A setgid state root propagates the setgid bit to children;
            # the run directory itself must stay owner-only (mode 0700).
            os.chmod(path, 0o700)
    return directory


def _read(directory: Path) -> dict[str, Any]:
    return run_store.load(directory)

def get_run(run_id: str, *, read_only: bool = False) -> dict[str, Any]:
    if not read_only:
        with maintenance_lock():
            return _read(_directory(run_id))
    try:
        with maintenance_lock(create=False) as state:
            return run_store.peek(_directory(run_id, read_only_state=state))
    except FileNotFoundError as exc:
        raise ValueError("unknown local run") from exc


def _executable(value: str) -> str:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("use an absolute executable path")
    if path.resolve().name in _SHELLS or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("choose a trusted executable rather than a shell")
    return str(path)




@guarded_operation
def start_run(
    workspace_id: str, request: str, check: list[str], *,
    project_id: str | None = None, worker_image: str | None = None,
    queue: bool = False, patch: Path | None = None, executor: str | None = None,
    request_key: str | None = None, beads_task: str | None = None, spec_change: str | None = None,
    beads_root: Path | None = None, beads_manifest: Path | None = None,
    resource_memory_bytes: int | None = None,
    resource_cpus: float | None = None,
    resource_timeout_seconds: int | None = None,
    mcp_workflow: dict[str, Any] | None = None,
) -> dict[str, Any]:
    request = request.strip()
    request_limit = 16_000
    if beads_task is not None:
        from mcp_lab.beads import MAX_REQUEST_CHARS, TASK_ID

        if not TASK_ID.fullmatch(beads_task):
            raise ValueError("use a valid Beads task ID")
        request_limit = MAX_REQUEST_CHARS  # title, separator and entire description
    if not request or len(request) > request_limit:
        raise ValueError(f"request must contain 1–{request_limit} characters")
    if not check or any("\0" in argument for argument in check):
        raise ValueError("a verification executable and optional arguments are required")
    check = [_workflow_executable(check[0], worker_image), *check[1:]]
    if patch is not None and executor is not None:
        raise ValueError("choose either a patch or an executor")
    if queue and (not worker_image or (patch is None) == (executor is None)):
        raise ValueError("--queue requires --worker-image and exactly one patch or executor")
    if beads_task is not None:
        if request_key is not None:
            raise ValueError("the Beads task ID supplies the request key")
        request_key = f"beads:{beads_task}"
    elif request_key is not None and request_key.startswith("beads:"):
        raise ValueError("use --beads-task for Beads request keys")
    if beads_root is not None and beads_task is None:
        raise ValueError("Beads admission needs a task ID")
    if spec_change is not None and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", spec_change):
        raise ValueError("use an OpenSpec change name with --spec-change")
    if request_key is not None and not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", request_key):
        raise ValueError("use a request key of 1–128 letters, digits or ._:-")
    if request_key is not None and not queue and beads_task is None:
        raise ValueError("--request-key requires --queue")
    if resource_memory_bytes is not None and (
        not isinstance(resource_memory_bytes, int)
        or isinstance(resource_memory_bytes, bool)
        or resource_memory_bytes <= 0
    ):
        raise ValueError("resource_memory_bytes must be a positive integer")
    if resource_cpus is not None and (
        isinstance(resource_cpus, bool)
        or not isinstance(resource_cpus, (int, float))
        or not 0 < resource_cpus < float("inf")
    ):
        raise ValueError("resource_cpus must be a positive finite number")
    if resource_timeout_seconds is not None and (
        not isinstance(resource_timeout_seconds, int)
        or isinstance(resource_timeout_seconds, bool)
        or resource_timeout_seconds <= 0
    ):
        raise ValueError("resource_timeout_seconds must be a positive integer")
    candidate = _read_patch(patch) if queue and patch is not None else None
    selected_executor = _workflow_executable(executor, worker_image) if queue and executor is not None else None
    _, root = resolve_workspace(workspace_id)
    home = private_state_dir()
    if home.is_relative_to(root):
        raise ValueError("MCP Lab state for run attempts must be outside the registered worktree")
    spec = {}
    if spec_change:
        from mcp_lab.openspec import spec_evidence
        spec = spec_evidence(workspace_id, spec_change)
    if request_key is not None:
        identity = [
            project_id, request, check, worker_image, selected_executor,
            resource_memory_bytes, resource_cpus, resource_timeout_seconds,
            hashlib.sha256(candidate).hexdigest() if candidate is not None else None,
        ]
        if spec_change is not None:
            identity.append(spec_change)
            if spec:
                identity.append(spec["spec_sha256"])
        if mcp_workflow:
            identity.append(mcp_workflow)
        fingerprint = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        previous = run_store.find_submission(workspace_id, request_key)
        if previous is not None:
            return _match_submission(previous, fingerprint)
    git_paths = catalog_git_paths(root)
    git_options = ("-c", f"safe.directory={root}") if git_paths else ()
    git_root = Path(_git(root, home, *git_options, "rev-parse", "--show-toplevel"))
    if git_root != root:
        raise ValueError("register the Git repository root as the workspace")
    base = _git(root, home, *git_options, "rev-parse", "HEAD")
    if not _COMMIT.fullmatch(base):
        raise RuntimeError("could not capture the workspace commit")
    run_id = uuid.uuid4().hex
    directory = _directory(run_id)
    pending = directory.with_name(run_store.SUBMISSION_PREFIX + run_id)
    pending.touch(mode=0o600, exist_ok=False)
    directory.mkdir(mode=0o700)
    run = {
        "id": run_id, "workspace_id": workspace_id, "workspace_path": str(root),
        "base_commit": base, "request": request, "check": check,
        "status": "awaiting_candidate", "attempts": [],
    }
    if beads_task is not None:
        run["beads_task"] = beads_task
    if mcp_workflow:
        run["mcp_workflow"] = mcp_workflow
    if beads_root is not None:
        run["beads_admission"] = {
            "root": str(beads_root.resolve()),
            "manifest": str(beads_manifest.resolve()) if beads_manifest is not None else None,
        }
    if spec_change is not None:
        run["spec_change"] = spec_change
        run.update(spec)
    if project_id is not None:
        run["project_id"] = project_id
    if worker_image is not None:
        run["worker_image"] = worker_image
    if resource_memory_bytes is not None:
        run["resource_memory_bytes"] = resource_memory_bytes
    if resource_cpus is not None:
        run["resource_cpus"] = resource_cpus
    if resource_timeout_seconds is not None:
        run["resource_timeout_seconds"] = resource_timeout_seconds
    _write(directory / "request.txt", (request + "\n").encode())
    if queue:
        run["status"] = "queued"
        if candidate is not None:
            _write(directory / "candidate.patch", candidate)
        if selected_executor is not None:
            run["executor"] = selected_executor
    if request_key is not None:
        # The request key also identifies an unqueued claim (an external
        # agent's awaiting_candidate run), so it is recorded either way.
        run["request_key"] = request_key
        run["request_fingerprint"] = fingerprint
    _sync_directory(directory.parent)
    if queue:
        _sync_directory(directory.parent.parent)
    if request_key is not None:
        previous = run_store.enqueue_once(run)
        if previous is not None:
            shutil.rmtree(directory)
            pending.unlink()
            return _match_submission(previous, fingerprint)
    else:
        _save(directory, run)
    pending.unlink()
    return run


def _match_submission(previous: dict[str, Any], fingerprint: str) -> dict[str, Any]:
    if previous["request_fingerprint"] != fingerprint:
        raise ValueError("request key is already associated with a different submission")
    return previous


def _read_patch(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_PATCH:
            raise ValueError("candidate must be a regular patch file of at most 2 MiB")
        content = source.read(_MAX_PATCH + 1)
    if not content or len(content) > _MAX_PATCH:
        raise ValueError("candidate must be a non-empty patch of at most 2 MiB")
    return content


def _workflow_executable(value: str, image: str | None) -> str:
    if image is None:
        return _executable(value)
    if not Path(value).is_absolute() or Path(value).name in _SHELLS:
        raise ValueError("choose a trusted absolute executable in the worker image")
    return value


EXECUTION_MODE_ENV = "MCP_LAB_EXECUTION_MODE"
EXECUTION_MODE_BROKER = "broker"
EXECUTION_MODE_DIRECT = "direct"


class ExecutionModeError(RuntimeError):
    """The configured execution mode cannot be honoured; never falls back."""


def execution_mode() -> str:
    """Resolve the execution mode from unambiguous configuration.

    Hardened broker execution is the default and the only production mode.
    Direct Docker execution exists only for an explicitly selected local
    development environment; there is no implicit transition between the
    two modes and an invalid value is a hard configuration error.
    """
    configured = os.environ.get(EXECUTION_MODE_ENV)
    if configured is None or not configured.strip():
        return EXECUTION_MODE_BROKER
    mode = configured.strip().lower()
    if mode not in (EXECUTION_MODE_BROKER, EXECUTION_MODE_DIRECT):
        raise ExecutionModeError(
            f"{EXECUTION_MODE_ENV} must be 'broker' or 'direct'; got {configured!r}"
        )
    return mode


def _launch(
    argv: list[str], workspace: Path, home: Path, *, image: str | None = None,
    memory_bytes: int | None = None, cpus: float | None = None,
    timeout_seconds: int | None = None, workspace_id: str | None = None,
    idempotency_key: str | None = None, expected_tree: str | None = None,
    **variables: str,
) -> ProcessResult:
    if image is not None:
        mode = execution_mode()
        if mode == EXECUTION_MODE_DIRECT:
            # Explicit local development mode only: hardened deployments
            # never reach this branch.
            from mcp_lab.docker_worker import launch

            return launch(
                image, argv, workspace, home, variables,
                memory_bytes=memory_bytes, cpus=cpus, timeout_seconds=timeout_seconds,
            )
        from mcp_lab.broker import broker_socket_from_environment

        broker_socket = broker_socket_from_environment()
        if broker_socket is None:
            raise ExecutionModeError(
                "hardened execution requires the Host Execution Broker: point "
                "MCP_LAB_BROKER_SOCKET at the broker socket, or explicitly select "
                "the local development mode with MCP_LAB_EXECUTION_MODE=direct"
            )
        return _launch_via_broker(
            broker_socket, image, argv, workspace, variables,
            memory_bytes=memory_bytes, cpus=cpus, timeout_seconds=timeout_seconds,
            workspace_id=workspace_id, idempotency_key=idempotency_key,
            expected_tree=expected_tree,
        )
    total = 180 if timeout_seconds is None else timeout_seconds
    if "MCP_LAB_CHECK_FILE" in variables:
        variables = variables | {"MCP_LAB_REVIEW_BUDGET_SECONDS": str(total)}
    return run_bounded_process(
        argv, cwd=workspace, environment=git_environment(home) | variables,
        timeout_seconds=total,
        max_total_output_bytes=_MAX_PATCH,
    )


def _launch_via_broker(
    socket_path: Path, image: str, argv: list[str], workspace: Path,
    variables: dict[str, str], *, memory_bytes: int | None, cpus: float | None,
    timeout_seconds: int | None, workspace_id: str | None, idempotency_key: str | None,
    expected_tree: str | None,
) -> ProcessResult:
    """Run one Docker worker through the Host Execution Broker.

    The broker is the configured execution path when a socket is present: the
    hardened Core has no Docker access of its own, so every worker goes through
    the broker's authorized, audited and bounded surface. The call is
    synchronous — it returns once the worker has finished.
    """
    from mcp_lab.broker import BrokerClient

    if not workspace_id or not idempotency_key:
        raise ValueError("broker execution requires a workspace id and an idempotency key")
    if not expected_tree:
        raise ValueError("broker execution requires the tree verified for the attempt")
    limits: dict[str, object] = {}
    if memory_bytes is not None:
        limits["memory_bytes"] = memory_bytes
    if cpus is not None:
        limits["cpus"] = cpus
    if timeout_seconds is not None:
        limits["timeout_seconds"] = timeout_seconds
    # The client deadline covers the worker's own budget (broker default: 180
    # seconds) plus a fixed margin for container startup and teardown, so a
    # stalled broker fails the attempt instead of blocking the coordinator.
    client_timeout = float(limits.get("timeout_seconds") or 180) + 120.0
    try:
        result = BrokerClient(socket_path, timeout=client_timeout).call({
            "operation": "worker.start",
            "idempotency_key": idempotency_key,
            "workspace_id": workspace_id,
            "image": image,
            "argv": argv,
            "checkout": str(workspace),
            "inputs": {name: str(path) for name, path in variables.items()},
            "limits": limits,
            "expected_tree": expected_tree,
        })
    except OSError as exc:
        # A transport failure is an explicit attempt failure: the broker is
        # the only production execution path and there is no fallback.
        raise ExecutionModeError(
            f"the Host Execution Broker is unavailable at {socket_path}: {exc}"
        ) from exc
    exit_code = result.get("exit_code")
    returncode = exit_code if isinstance(exit_code, int) else 1
    return ProcessResult(returncode, result.get("stdout", ""), result.get("stderr", ""))


class RunBusyError(ValueError):
    """An operation already holds the run lock."""


@contextmanager
def _exclusive_operation(path: Path, message: str) -> Iterator[None]:
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(descriptor, "rb") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RunBusyError(message) from exc
        yield


@contextmanager
def _locked_run(run_id: str) -> Iterator[tuple[Path, dict[str, Any]]]:
    with maintenance_lock():
        directory = _directory(run_id)
        if not directory.is_dir():
            raise ValueError("unknown local run")
        with _exclusive_operation(directory / "lock", "a workflow operation is already running"):
            yield directory, _read(directory)


@contextmanager
def _workflow_scratch(directory: Path) -> Iterator[Path]:
    """Reuse the run's disposable staging path while the caller owns its lock."""
    root = private_state_dir() / WORKFLOW_SCRATCH
    root.mkdir(mode=0o700, exist_ok=True)
    _assert_owned_private(root, directory=True)
    stage = root / directory.name
    remove_workflow_scratch(stage)
    stage.mkdir(mode=0o700)
    try:
        yield stage
    finally:
        remove_workflow_scratch(stage)


def cancel_run(run_id: str) -> dict[str, Any]:
    """Cancel a waiting run while preserving its audit history.

    SQLite owns the run payload; the per-run directory only holds candidate
    evidence. A run whose evidence directory was lost (interrupted staging
    cleanup, or a state restore that returned directories without rows) still has
    an authoritative row, and leaving it active would strand the workspace in
    "active workflows" forever. Such a run is cancelled from its row: no evidence
    file is read, and the transition is still recorded in the event history.
    """
    directory = _directory(run_id)
    if not directory.is_dir():
        with maintenance_lock():
            run = run_store.load(directory)
            if run["status"] == "cancelled":
                return run
            if run["status"] not in {"queued", "awaiting_candidate", "interrupted"}:
                raise ValueError("only a waiting or interrupted workflow run can be cancelled")
            run["status"] = "cancelled"
            run.pop("dispatch_wait", None)
            run_store.save(run)
            return run
    with _locked_run(run_id) as (directory, run):
        if run["status"] == "cancelled":
            return run
        if run["status"] not in {"queued", "awaiting_candidate", "interrupted"}:
            raise ValueError("only a waiting or interrupted workflow run can be cancelled")
        run["status"] = "cancelled"
        run.pop("dispatch_wait", None)
        _save(directory, run)
        return run


def _stage_checkpoint(
    directory: Path, run: dict[str, Any], progress: str, next_step: str, draft: bytes | None,
) -> None:
    """Stage private bytes before committing the new pointer with the next run save."""
    previous = run.get("checkpoint") or {}
    checkpoint = {
        **previous, "revision": previous.get("revision", 0) + 1,
        "saved_at": int(time.time()), "progress": progress, "next_step": next_step,
    }
    if draft is not None:
        # Alternate slots so a failed SQLite commit leaves the prior draft readable.
        slot = 1 - previous.get("slot", 0)
        _write(directory / f"handoff-{slot}.patch", draft)
        checkpoint.update(slot=slot, sha256=hashlib.sha256(draft).hexdigest())
    run["checkpoint"] = checkpoint


def _clear_dispatch_wait(run: dict[str, Any]) -> int:
    """Keep the saved input independent of transient Broker/Beads wait reasons."""
    wait = run.pop("dispatch_wait", None) or {}
    # Older queued receipts identified the pending input only by this reason.
    # A committed running attempt always owns its own input instead.
    if run["status"] in {"queued", "failed"} and wait.get("reason") == "broker_admission":
        run["pending_input"] = True
    return wait.get("retry_count", 0)


def _saved_candidate(directory: Path, run: dict[str, Any]) -> Path | None:
    if run.get("pending_input"):
        return None if run.get("executor") else directory / "candidate.patch"
    attempts = run["attempts"]
    if attempts and attempts[-1].get("input") in {"patch", "executor"}:
        saved = directory / f"attempt-{len(attempts)}" / "candidate.patch"
        if attempts[-1]["input"] == "patch" or saved.exists():
            return saved
        return None
    saved = directory / "candidate.patch"
    return saved if saved.exists() else None


def _rebase_checkout(run: dict[str, Any], head: str, branch: str) -> Path:
    from mcp_lab.workspace_files import _git as inspect_git, _workspace

    _, root, actual_head, actual_branch = _workspace(run["workspace_id"], include_branch=True)
    if str(root) != run["workspace_path"] or head != actual_head or actual_branch != branch:
        raise ValueError("the workspace path, branch or HEAD changed; inspect it again")
    if inspect_git(root, "status", "--porcelain=v1", "-z", "--untracked-files=normal",
                   "--ignore-submodules=none"):
        raise ValueError("candidate rebase requires a clean workspace checkout")
    return root


def _rebase_owner(run: dict[str, Any], principal: str | None) -> None:
    from datetime import datetime

    from mcp_lab import beads

    admission = run["beads_admission"]
    try:
        manifest = Path(admission["manifest"]) if admission["manifest"] else None
        with beads._reader(Path(admission["root"]), run["workspace_id"], manifest) as read:
            task = beads._exact_task(read, run["beads_task"])
        lease = datetime.fromisoformat(task.get("lease_expires_at", ""))
        live = lease.tzinfo is not None and lease.timestamp() > time.time()
    except (OSError, RuntimeError, TypeError, ValueError, OverflowError):
        raise ValueError("the native task or its lease could not be verified; inspect dev_context") from None
    if not principal or not live or task.get("status") != "in_progress" or task.get("assignee") != principal:
        raise ValueError("the task is not owned by this session under a live lease; inspect dev_context")
    if beads._request(task) != run["request"]:
        raise ValueError("the Beads requirements no longer match the recorded run")


def queue_rebase(
    directory: Path, run: dict[str, Any], *, principal: str, expected_base: str,
    expected_head: str, expected_branch: str, expected_revision: int, expected_candidate_sha256: str,
) -> dict[str, Any]:
    """With the caller holding the run lock and current token, queue an exact replay."""
    from mcp_lab.delivery import _compare_rebase_paths
    from mcp_lab.developer import resolve_claim_profile
    from mcp_lab.openspec import check_spec_evidence
    from mcp_lab.projects import get_project

    if (
        not isinstance(expected_base, str) or not _COMMIT.fullmatch(expected_base)
        or not isinstance(expected_head, str) or not _COMMIT.fullmatch(expected_head)
        or len(expected_head) != len(expected_base) or expected_head == expected_base
        or not isinstance(expected_branch, str) or not 1 <= len(expected_branch) <= 255
        or not isinstance(expected_candidate_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", expected_candidate_sha256)
        or type(expected_revision) is not int or expected_revision < 0
    ):
        raise ValueError("use distinct full Git base and HEAD IDs, branch, candidate SHA-256 and checkpoint revision")
    if (
        run["status"] not in {"failed", "verified"} or not run.get("beads_admission")
        or not run.get("beads_task") or not run.get("worker_image") or run.get("beads_principal") != principal
        or any(key in run for key in ("delivery", "local_publication", "beads_outcome"))
        or (run.get("review") or {}).get("decision") == "running"
    ):
        raise ValueError("only a failed or verified, unpublished and unfinished Beads run can be rebased")
    if run.get("request_key") != f"beads:{run['beads_task']}" or run["base_commit"] != expected_base:
        raise ValueError("the task run or its base changed; refresh dev_context")
    attempts = run["attempts"]
    history = run.setdefault("base_rebases", [])
    if len(attempts) >= _MAX_ATTEMPTS or len(history) >= _MAX_ATTEMPTS:
        raise ValueError("the attempt or rebase limit has been reached")
    checkpoint = run.get("checkpoint") or {}
    if checkpoint.get("revision", 0) != expected_revision:
        raise ValueError("the checkpoint changed; refresh dev_context")
    destination = (run.get("mcp_workflow") or {}).get("destination")
    if destination is not None and (
        not isinstance(destination, list) or len(destination) != 2 or destination[1] != expected_branch
    ):
        raise ValueError("the selected branch does not match the run's configured destination")
    _rebase_owner(run, principal)
    root = _rebase_checkout(run, expected_head, expected_branch)
    if run.get("project_id"):
        project = get_project(run["project_id"])
        if project.workspace_id != run["workspace_id"] or project.path not in {None, str(root)}:
            raise ValueError("the run's project no longer matches this workspace")
    resolve_claim_profile(run["beads_task"], run["workspace_id"])
    check_spec_evidence(run)
    _clear_dispatch_wait(run)
    latest = attempts[-1] if attempts and not run.get("pending_input") else {}
    try:
        # Bind the bytes this coordinator will actually recover after a restart.
        # A legacy result.patch can be previewable even without a saved input.
        saved = _saved_candidate(directory, run)
        if saved is None:
            raise ValueError("the candidate has no recoverable worker input")
        candidate = _read_patch(saved)
        if run["status"] == "verified":
            old_tree = latest.get("verified_tree")
            if latest.get("status") != "verified" or not isinstance(old_tree, str) or not _COMMIT.fullmatch(old_tree):
                raise ValueError("the latest verified tree cannot be proved")
            if run.get("result_sha256") != expected_candidate_sha256 or candidate != _verified_patch(directory, run):
                raise ValueError("the recoverable input does not match the verified candidate")
        elif checkpoint.get("sha256") != expected_candidate_sha256:
            raise ValueError("the failed candidate is not bound to the exact saved draft")
    except OSError:
        raise ValueError("the saved candidate is unavailable") from None
    if (
        hashlib.sha256(candidate).hexdigest() != expected_candidate_sha256
        or checkpoint.get("sha256", expected_candidate_sha256) != expected_candidate_sha256
    ):
        raise ValueError("the saved candidate differs from the requested digest or checkpoint")
    try:
        with _workflow_scratch(directory) as stage:
            patch_path = stage / "saved.patch"
            _write(patch_path, candidate)
            checkout, home = _checkout(root, stage, expected_base)
            _git(checkout, home, "apply", "--index", "--", str(patch_path))
            previous_tree = _git(checkout, home, "write-tree")
            if run["status"] == "verified":
                _require_checkout(checkout, home, latest["verified_tree"], expected_base)
            comparison = _compare_rebase_paths(root, home, expected_base, expected_head, checkout)
            if comparison == "unchanged_paths":
                successor = stage / "successor"
                successor.mkdir(mode=0o700)
                new_checkout, new_home = _checkout(root, successor, expected_head)
                _git(new_checkout, new_home, "apply", "--index", "--", str(patch_path))
                proposed_tree = _git(new_checkout, new_home, "write-tree")
                _require_checkout(new_checkout, new_home, proposed_tree, expected_head)
                if proposed_tree == _git(new_checkout, new_home, "rev-parse", "HEAD^{tree}"):
                    comparison = "content_present"
    except (OSError, RuntimeError, ValueError):
        raise ValueError("cannot replay the exact saved candidate on the compared Git bases") from None
    if comparison == "content_present":
        raise ValueError("candidate content is already present; verify that evidence separately")
    if comparison != "unchanged_paths":
        raise ValueError("candidate paths overlap changes on HEAD; reconcile the patch separately")
    # Repeat the mutable checks after staging. No committed input file was
    # overwritten. The queue checks the same immutable proposal before testing.
    check_spec_evidence(run)
    _rebase_owner(run, principal)
    _rebase_checkout(run, expected_head, expected_branch)
    for attempt in attempts:
        attempt.setdefault("base_commit", expected_base)
    history.append({
        "from_base": expected_base, "to_base": expected_head, "branch": expected_branch,
        "from_status": run["status"], "source_attempt_id": latest.get("id"),
        "source_attempt_base": latest.get("base_commit"), "source_tree": previous_tree,
        "candidate_sha256": expected_candidate_sha256, "proposed_tree": proposed_tree,
        "checkpoint": checkpoint, "review": run.pop("review", None),
        "error": run.get("error"), "saved_at": int(time.time()),
    })
    for key in ("result_patch", "result_sha256", "error"):
        run.pop(key, None)
    run.update(
        status="queued", base_commit=expected_head,
        rebase_check={"candidate_sha256": expected_candidate_sha256, "tree": proposed_tree, "branch": expected_branch},
    )
    _stage_checkpoint(directory, run, "Exact candidate rebased; prior verification is historical",
                      "Wait for verification in dev_results, then review the new tree.", None)
    _save(directory, run)
    return {
        "run_id": run["id"], "task_id": run["beads_task"], "status": "queued",
        "base_commit": expected_head, "proposed_tree": proposed_tree, "verified": False,
        "checkpoint_revision": run["checkpoint"]["revision"],
    }


def _read_rebase_input(directory: Path, run: dict[str, Any]) -> bytes:
    from mcp_lab.developer import resolve_claim_profile
    from mcp_lab.openspec import check_spec_evidence

    plan = run["rebase_check"]
    saved = _saved_candidate(directory, run)
    try:
        candidate = _read_patch(saved) if saved is not None else None
    except OSError:
        raise ValueError("the saved rebase candidate is unavailable") from None
    if candidate is None or hashlib.sha256(candidate).hexdigest() != plan["candidate_sha256"]:
        raise ValueError("the saved rebase candidate is missing or changed")
    _rebase_checkout(run, run["base_commit"], plan["branch"])
    _rebase_owner(run, run.get("beads_principal"))
    resolve_claim_profile(run["beads_task"], run["workspace_id"])
    check_spec_evidence(run)
    return candidate


def retry_run(run_id: str, *, require_beads_attempt: str | None = None) -> dict[str, Any]:
    """Return a failed Docker run to the queue using its saved inputs."""
    with _locked_run(run_id) as (directory, run):
        if require_beads_attempt is not None:
            current = run.get("beads_attempt")
            if not isinstance(current, str) or current != require_beads_attempt:
                raise ValueError("the attempt is no longer current; re-claim the task")
        if run["status"] != "failed" or not run.get("worker_image"):
            raise ValueError("only a failed Docker workflow run can be queued for retry")
        if len(run["attempts"]) >= _MAX_ATTEMPTS:
            raise ValueError("attempt limit reached; retained evidence is available through status")
        _clear_dispatch_wait(run)
        if run.get("rebase_check"):
            _read_rebase_input(directory, run)
        else:
            saved = _saved_candidate(directory, run)
            if saved is not None:
                _read_patch(saved)
            elif not run.get("executor"):
                raise ValueError("workflow has no saved patch or executor")
        run.pop("error", None)
        run["status"] = "queued"
        _save(directory, run)
        return run


def _remove_interrupted_checkout(directory: Path, attempt_number: int) -> None:
    attempt = directory / f"attempt-{attempt_number}"
    if attempt.is_symlink() or not attempt.is_dir():
        return
    for scratch in attempt.glob("checkout-*"):
        if scratch.is_dir() and not scratch.is_symlink():
            shutil.rmtree(scratch)


class _TransferredOwnership(Exception):
    """Internal signal: the native ownership moved under a run."""

    def __init__(self, owner: str):
        super().__init__(owner)
        self.owner = owner


def _wait_for_beads(directory: Path, run: dict[str, Any], *, defer: bool) -> bool:
    from mcp_lab.beads import OwnershipError, is_ready, owner_of

    admission = run["beads_admission"]
    manifest = Path(admission["manifest"]) if admission["manifest"] else None
    principal = run.get("beads_principal")
    try:
        if isinstance(principal, str):
            # A claimed task is in_progress and has left the ready list: the
            # native ownership of the run's principal is the live proof.
            owner = owner_of(
                Path(admission["root"]), run["workspace_id"], run["beads_task"],
                manifest_path=manifest,
            )
            if owner is not None and owner != principal and not defer:
                # Ownership moved under the run: report it to the agent
                # instead of treating the task as merely not ready.
                raise _TransferredOwnership(owner)
            ready = owner == principal
        else:
            ready = is_ready(
                Path(admission["root"]), run["workspace_id"], run["beads_task"],
                manifest_path=manifest,
            )
        if ready:
            return False
    except _TransferredOwnership as transferred:
        raise OwnershipError(
            f"the task ownership was transferred to {transferred.owner}"
        ) from None
    except (OSError, ValueError, RuntimeError) as exc:
        reason = "beads_unavailable"
        error = exc
    else:
        reason = "beads_not_ready"
        error = None
    if not defer:
        if error is not None:
            raise RuntimeError(f"Beads readiness check failed: {error}") from error
        raise ValueError(f"Beads task {run['beads_task']} is missing or not ready")
    if run["status"] == "running":
        run["attempts"][-1]["status"] = "interrupted"
    run["status"] = "queued"
    run["dispatch_wait"] = {"reason": reason, "retry_after": int(time.time()) + _BEADS_RECHECK_SECONDS}
    _save(directory, run)
    if error is not None:
        raise RuntimeError(f"Beads readiness check failed: {error}") from error
    return True


class _LeaseWatchdog:
    """Keep the native ownership lease alive while a long attempt executes.

    The first beat happens immediately and subsequent beats follow at a
    fixed interval. A rejected beat means the ownership was transferred;
    the attempt result is then downgraded instead of being recorded, so an
    execution longer than the native lease neither stalls nor double-runs.
    """

    def __init__(self, run: dict[str, Any], interval: float = 60.0):
        self._run = run
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.lost = False

    def start(self) -> None:
        admission = self._run.get("beads_admission") or {}
        principal = self._run.get("beads_principal")
        task_id = self._run.get("beads_task")
        workspace_id = self._run.get("workspace_id")
        if not (
            isinstance(principal, str) and isinstance(task_id, str)
            and isinstance(workspace_id, str) and admission
        ):
            return
        self._thread = threading.Thread(
            target=self._beat,
            args=(
                Path(admission["root"]), workspace_id, task_id, principal,
                Path(admission["manifest"]) if admission.get("manifest") else None,
            ),
            name="mcp-lab-lease-watchdog",
            daemon=True,
        )
        self._thread.start()

    def _beat(
        self, root: Path, workspace_id: str, task_id: str,
        principal: str, manifest: Path | None,
    ) -> None:
        from mcp_lab import beads as beads_service

        while not self._stop.is_set():
            try:
                if not beads_service.heartbeat(
                    root, workspace_id, task_id, principal, manifest_path=manifest,
                ):
                    self.lost = True
                    return
            except (OSError, ValueError, RuntimeError):
                pass
            self._stop.wait(self._interval)

    def stop(self) -> bool:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        return self.lost


def resume_run(
    run_id: str, patch: Path | None, executor: str | None, *,
    recover: bool = False, require_beads_attempt: str | None = None,
    patch_content: bytes | None = None,
) -> dict[str, Any]:
    from mcp_lab.broker import BrokerError
    with _locked_run(run_id) as (directory, run):
        if require_beads_attempt is not None:
            current = run.get("beads_attempt")
            if not isinstance(current, str) or current != require_beads_attempt:
                raise ValueError("the attempt is no longer current; re-claim the task")
        if recover and run["status"] not in {"queued", "running", "interrupted"}:
            return run
        # An interrupted run (ownership transferred during verification) is
        # resumable through an explicit resume; its last attempt is already
        # marked interrupted and a fresh attempt starts below. It is not
        # auto-recovered by work_queue, which selects only queued/running.
        resumable = run["status"] in {"running", "interrupted"}
        if run["status"] == "cancelled":
            raise ValueError("cancelled workflow runs cannot be resumed")
        supplied = sum(item is not None for item in (patch, executor, patch_content))
        if supplied > 1:
            raise ValueError("choose either a patch or an executor")
        rebase = run.get("rebase_check")
        if rebase and supplied:
            raise ValueError("the exact rebased candidate is awaiting verification; inspect dev_results")
        if run["status"] == "verified":
            if not supplied:
                return run
            if (run.get("review") or {}).get("decision") != "changes_requested":
                # Never return the old verified tree as proof for a different submission.
                if executor is not None:
                    same = executor == run.get("executor")
                else:
                    retry = _read_patch(patch) if patch is not None else patch_content
                    same = retry == _verified_patch(directory, run)
                if not same:
                    raise ValueError("this run verified a different candidate; replacement requires changes_requested")
                return run
        attempts = run["attempts"]
        if resumable and attempts:
            _remove_interrupted_checkout(directory, len(attempts))
        if len(attempts) >= _MAX_ATTEMPTS:
            if recover and resumable:
                attempts[-1]["status"] = "interrupted"
                run["status"] = "failed"
                run["error"] = "attempt limit reached after interruption"
                _save(directory, run)
                return run
            raise ValueError("attempt limit reached; retained evidence is available through status")
        selected_executor = _workflow_executable(executor, run.get("worker_image")) if executor is not None else None
        candidate = _read_patch(patch) if patch is not None else patch_content
        if candidate is not None and not 0 < len(candidate) <= _MAX_PATCH:
            raise ValueError("candidate must be a non-empty patch of at most 2 MiB")
        admission_retries = _clear_dispatch_wait(run)
        if rebase:
            try:
                candidate = _read_rebase_input(directory, run)
            except (OSError, RuntimeError, ValueError):
                if not recover:
                    raise
                if resumable and attempts:
                    attempts[-1]["status"] = "interrupted"
                run.update(status="failed", error="rebase preconditions changed; inspect HEAD and saved candidate")
                _save(directory, run)
                return run
        if candidate is None and selected_executor is None:
            saved = _saved_candidate(directory, run)
            if saved is not None:
                candidate = _read_patch(saved)
            elif run.get("executor"):
                selected_executor = _workflow_executable(run["executor"], run.get("worker_image"))
            else:
                raise ValueError("provide --patch or --executor for the first attempt")
        _, root = resolve_workspace(run["workspace_id"])
        if str(root) != run["workspace_path"] or directory.is_relative_to(root):
            raise ValueError("registered workspace path changed after the run started")
        if run.get("beads_admission"):
            defer = (
                run["status"] in {"queued", "running", "interrupted"}
                and patch is None and executor is None and patch_content is None
            )
            if _wait_for_beads(directory, run, defer=defer):
                return run
        if resumable:
            attempts[-1]["status"] = "interrupted"
        attempt_dir = directory / f"attempt-{len(attempts) + 1}"
        # A previous process may have staged this number without committing it.
        if attempt_dir.exists():
            shutil.rmtree(attempt_dir)
        attempt_dir.mkdir(mode=0o700)
        if candidate is not None:
            _write(attempt_dir / "candidate.patch", candidate)
            run.pop("executor", None)
        else:
            run["executor"] = selected_executor
        _sync_directory(directory)
        attempt = {
            "id": uuid.uuid4().hex, "status": "running", "directory": str(attempt_dir),
            "input": "patch" if candidate is not None else "executor",
        }
        if run.get("base_rebases"):
            attempt["base_commit"] = run["base_commit"]
        attempts.append(attempt)
        if patch_content is not None and require_beads_attempt is not None:
            _stage_checkpoint(
                directory, run, "Patch submitted for verification",
                "Check dev_results and follow the current dev_context handoff.", patch_content,
            )
        run.pop("review", None)
        run.pop("result_patch", None)
        run.pop("result_sha256", None)
        run.pop("pending_input", None)
        run.pop("error", None)
        run["status"] = "running"
        _save(directory, run)
        watch = _LeaseWatchdog(run)
        watch.start()
        try:
            from mcp_lab.openspec import check_spec_evidence
            check_spec_evidence(run)
            with tempfile.TemporaryDirectory(prefix="checkout-", dir=attempt_dir) as scratch:
                _verify(root, directory, attempt_dir, Path(scratch), run, attempt, candidate, selected_executor)
            check_spec_evidence(run)
            if rebase:
                _rebase_checkout(run, run["base_commit"], rebase["branch"])
                _rebase_owner(run, run.get("beads_principal"))
        except BrokerError as exc:
            watch.stop()
            if exc.code in {"admission", "resource_impossible"}:
                # The check can be refused after the executor emitted a patch.
                # Retry those exact bytes, not a new invocation of the executor.
                generated = attempt_dir / "candidate.patch"
                if candidate is None and generated.exists():
                    candidate = _read_patch(generated)
                if candidate is not None:
                    _write(directory / "candidate.patch", candidate)
                    run.pop("executor", None)
                else:
                    (directory / "candidate.patch").unlink(missing_ok=True)
                run["pending_input"] = True
                attempts.pop()
                if exc.code == "resource_impossible":
                    run["status"] = "failed"
                    run["error"] = (
                        f"resource request is impossible: {exc}. "
                        "The worker's requested resources exceed the broker's maximum budget. "
                        "Reduce the worker's CPU/memory/PID request or increase the broker's limits."
                    )
                else:
                    delay = min(_MAX_ADMISSION_BACKOFF_SECONDS,
                                _ADMISSION_RETRY_SECONDS * 2 ** min(admission_retries, 3))
                    run["status"] = "queued"
                    run["dispatch_wait"] = {
                        "reason": "broker_admission",
                        "retry_after": int(time.time()) + delay,
                        "retry_count": admission_retries + 1,
                        "detail": str(exc),
                    }
                # Until the new receipt commits, recovery still reads attempt_dir.
                _save(directory, run)
                shutil.rmtree(attempt_dir, ignore_errors=True)
                return run
            attempt.update(status="failed", error=str(exc))
        except (OSError, ValueError, RuntimeError) as exc:
            attempt.update(status="failed", error=str(exc))
        if watch.stop() and attempt["status"] == "verified":
            attempt.update(
                status="interrupted",
                error="the task ownership was transferred during verification",
            )
        if rebase:
            if attempt["status"] == "verified" or attempt.get("check_exit_code", 0) != 0:
                run.pop("rebase_check", None)
            if attempt["status"] != "verified":
                attempt.pop("verified_tree", None)
                run.pop("result_patch", None)
                run.pop("result_sha256", None)
        run["status"] = attempt["status"]
        run_store.save(run, completing=attempt["id"])
        return run


def _checkout(root: Path, directory: Path, base: str) -> tuple[Path, Path]:
    home = directory / "home"
    home.mkdir(mode=0o700)
    checkout = directory / "checkout"
    git_paths = catalog_git_paths(root)
    git_environment = None
    if git_paths:
        git_config = home / "catalog.gitconfig"
        for trusted_path in git_paths:
            _git(home, home, "config", "--file", str(git_config), "--add", "safe.directory", str(trusted_path))
        git_environment = {"GIT_CONFIG_GLOBAL": str(git_config)}
    object_format = _git(root, home, "rev-parse", "--show-object-format", environment=git_environment)
    _git(directory, home, "init", "--quiet", f"--object-format={object_format}", str(checkout))
    _git(checkout, home, "fetch", "--depth=1", "--no-tags", "--no-recurse-submodules", "--", str(root), base,
         environment=git_environment)
    _git(checkout, home, "checkout", "--detach", base)
    return checkout, home


def _require_checkout(checkout: Path, home: Path, tree: str, base: str) -> None:
    if (
        _git(checkout, home, "write-tree") != tree
        or _git(checkout, home, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "--")
        or _git(checkout, home, "rev-parse", "HEAD") != base
    ):
        raise ValueError("the candidate checkout changed")


def _verified_patch(directory: Path, run: dict[str, Any]) -> bytes:
    attempt = run["attempts"][-1]
    result_path = (
        directory / f"attempt-{len(run['attempts'])}" / "candidate.patch"
        if attempt.get("input") in {"patch", "executor"}
        else directory / "result.patch"
    )
    result = _read_patch(result_path)
    if "result_sha256" in run and run["result_sha256"] != hashlib.sha256(result).hexdigest():
        raise ValueError("the verified patch checksum changed")
    return result


def _snapshot(directory: Path, stage: Path, run: dict[str, Any]) -> tuple[Path, Path, Path, str]:
    if run["status"] != "verified":
        raise ValueError("the workflow must pass verification first")
    from mcp_lab.openspec import check_spec_evidence
    check_spec_evidence(run)
    _, root = resolve_workspace(run["workspace_id"])
    if str(root) != run["workspace_path"] or stage.is_relative_to(root):
        raise ValueError("registered workspace path changed after the run started")
    tree = run["attempts"][-1]["verified_tree"]
    checkout, home = _checkout(root, stage, run["base_commit"])
    patch = stage / "verified.patch"
    result = _verified_patch(directory, run)
    _write(patch, result)
    _git(checkout, home, "apply", "--index", "--", str(patch))
    _require_checkout(checkout, home, tree, run["base_commit"])
    return checkout, home, patch, tree


def review_run(
    run_id: str, reviewer: str, *, require_beads_attempt: str | None = None,
    memory_bytes: int | None = None,
) -> dict[str, Any]:
    with _locked_run(run_id) as (directory, run):
        if require_beads_attempt is not None and run.get("beads_attempt") != require_beads_attempt:
            raise ValueError("the attempt is no longer current; re-claim the task")
        reviewer = _workflow_executable(reviewer, run.get("worker_image"))
        if run.get("delivery") or run.get("local_publication"):
            raise ValueError("review is locked after publication starts")
        if run.get("beads_outcome") is not None:
            raise ValueError("review is locked after Beads completion")
        if run["status"] != "verified":
            raise ValueError("the workflow must pass verification first")
        if require_beads_attempt is not None and run.get("beads_admission"):
            # The native close can precede its local receipt. Do not replace
            # the approval needed for a retry if the agent no longer owns it.
            _wait_for_beads(directory, run, defer=False)
        stage = Path(tempfile.mkdtemp(prefix="review-", dir=directory))
        review = {"decision": "running", "directory": str(stage)}
        run["review"] = review
        _save(directory, run)
        try:
            with _workflow_scratch(directory) as scratch:
                checkout, home, patch, tree = _snapshot(directory, scratch, run)
                verified_patch = _read_patch(patch)
                # Reuse the check bound to the run, not the current default.
                check_file = scratch / "review-check.json"
                _write(check_file, json.dumps(run["check"]).encode("utf-8"))
                result = _launch(
                    [reviewer], checkout, home, image=run.get("worker_image"),
                    memory_bytes=memory_bytes if memory_bytes is not None else run.get("resource_memory_bytes"),
                    cpus=run.get("resource_cpus"),
                    timeout_seconds=run.get("resource_timeout_seconds"),
                    workspace_id=run["workspace_id"],
                    idempotency_key=f"{run['id']}:review:{run['attempts'][-1]['id']}",
                    expected_tree=tree,
                    MCP_LAB_REQUEST_FILE=str(directory / "request.txt"),
                    MCP_LAB_PATCH_FILE=str(patch),
                    MCP_LAB_CHECK_FILE=str(check_file),
                )
                _write(stage / "review.stdout.txt", result.stdout.encode())
                _write(stage / "review.stderr.txt", result.stderr.encode())
                if result.returncode:
                    raise ValueError(f"reviewer exited with status {result.returncode}")
                verdict = json.loads(result.stdout)
                if (
                    not isinstance(verdict, dict)
                    or verdict.get("decision") not in ("approved", "changes_requested")
                    or not isinstance(verdict.get("summary"), str)
                    or not verdict["summary"].strip()
                    or len(verdict["summary"]) > 8000
                ):
                    raise ValueError("reviewer must return a decision and a non-empty summary")
                if _read_patch(patch) != verified_patch:
                    raise ValueError("reviewer changed the verified patch file")
                _require_checkout(checkout, home, tree, run["base_commit"])
                review.update(decision=verdict["decision"], summary=verdict["summary"], verified_tree=tree)
        except (OSError, RuntimeError, ValueError) as exc:
            review.update(decision="failed", error=str(exc))
        _save(directory, run)
        return run


def _verify(
    root: Path, directory: Path, attempt_dir: Path, scratch: Path, run: dict[str, Any],
    attempt: dict[str, Any], candidate: bytes | None, executor: str | None,
) -> None:
    checkout, home = _checkout(root, scratch, run["base_commit"])
    patch_path = attempt_dir / "candidate.patch"
    if executor is not None:
        base_tree = _git(checkout, home, "rev-parse", "HEAD^{tree}")
        generated = _launch(
            [executor], checkout, home, image=run.get("worker_image"),
            memory_bytes=run.get("resource_memory_bytes"),
            cpus=run.get("resource_cpus"),
            timeout_seconds=run.get("resource_timeout_seconds"),
            workspace_id=run["workspace_id"],
            idempotency_key=f"{run['id']}:{attempt['id']}:executor",
            expected_tree=base_tree,
            MCP_LAB_REQUEST_FILE=str(directory / "request.txt"),
        )
        _write(attempt_dir / "executor.stderr.txt", generated.stderr.encode())
        if generated.returncode:
            raise RuntimeError(f"local executor exited with status {generated.returncode}")
        candidate = generated.stdout.encode()
        if not candidate or len(candidate) > _MAX_PATCH:
            raise ValueError("executor must emit a non-empty patch of at most 2 MiB")
        if _git(checkout, home, "status", "--porcelain", "--untracked-files=normal"):
            raise ValueError("executor must emit the patch without editing the checkout")
        _write(patch_path, candidate)

    if candidate is None:
        raise ValueError("no local candidate patch")
    _git(checkout, home, "apply", "--index", "--", str(patch_path))
    expected_tree = _git(checkout, home, "write-tree")
    if expected_tree == _git(checkout, home, "rev-parse", "HEAD^{tree}"):
        raise ValueError("candidate does not change the recorded Git tree")
    rebase = run.get("rebase_check")
    if rebase:
        if expected_tree != rebase["tree"]:
            raise ValueError("the queued rebase did not reproduce its proposed tree")
        _rebase_checkout(run, run["base_commit"], rebase["branch"])
    result = _launch(
        run["check"], checkout, home, image=run.get("worker_image"),
        memory_bytes=run.get("resource_memory_bytes"),
        cpus=run.get("resource_cpus"),
        timeout_seconds=run.get("resource_timeout_seconds"),
        workspace_id=run["workspace_id"],
        idempotency_key=f"{run['id']}:{attempt['id']}:check",
        expected_tree=expected_tree,
    )
    _write(attempt_dir / "check.stdout.txt", result.stdout.encode())
    _write(attempt_dir / "check.stderr.txt", result.stderr.encode())
    attempt["check_exit_code"] = result.returncode
    if result.returncode:
        raise RuntimeError(f"verification exited with status {result.returncode}")
    _require_checkout(checkout, home, expected_tree, run["base_commit"])
    attempt.update(status="verified", verified_tree=expected_tree)
    run["result_patch"] = str(patch_path)
    run["result_sha256"] = hashlib.sha256(candidate).hexdigest()


def enqueue_next_beads(
    project_root: Path, workspace_id: str, check: list[str], *,
    project_id: str | None, worker_image: str, executor: str,
    spec_change: str | None = None, manifest_path: Path | None = None,
    resource_memory_bytes: int | None = None, resource_cpus: float | None = None,
    resource_timeout_seconds: int | None = None,
) -> dict[str, Any] | None:
    from mcp_lab.beads import next_request

    selected = next_request(project_root, workspace_id, manifest_path=manifest_path)
    if selected is None:
        return None
    task_id, request = selected
    return start_run(
        workspace_id, request, check, project_id=project_id, worker_image=worker_image,
        queue=True, executor=executor, beads_task=task_id, spec_change=spec_change,
        beads_root=project_root, beads_manifest=manifest_path,
        resource_memory_bytes=resource_memory_bytes, resource_cpus=resource_cpus,
        resource_timeout_seconds=resource_timeout_seconds,
    )


def _validate_slot_count(jobs: int) -> int:
    """Resolve the operator slot setting; 0 selects automatic capacity."""
    if isinstance(jobs, bool) or not isinstance(jobs, int):
        raise ValueError("workflow worker slot count must be an integer")
    if jobs < 0:
        raise ValueError("workflow worker slot count must be positive or 0 for automatic")
    return jobs


def _run_budgets(run: dict[str, Any]) -> tuple[int, Fraction | float]:
    memory = RUN_MEMORY_BYTES
    declared = run.get("resource_memory_bytes")
    if type(declared) is int and declared > 0:
        memory = declared
    cpus = float(RUN_CPUS)
    declared_cpus = run.get("resource_cpus")
    if type(declared_cpus) in (int, float) and declared_cpus > 0:
        cpus = float(declared_cpus)
    # Infinity from a malformed legacy record never fits a finite budget.
    return memory, cpu_budget(cpus) if cpus < float("inf") else cpus


def _broker_hard_limits(snapshot: dict[str, Any] | None) -> tuple[Fraction, int, int] | None:
    if not isinstance(snapshot, dict) or snapshot.get("status") != "ok":
        return None
    limits = snapshot.get("limits")
    if not isinstance(limits, dict):
        return None
    cpu, memory, pids = (limits.get(k) for k in (
        "max_total_cpus", "max_total_memory_bytes", "max_total_pids",
    ))
    if (type(cpu) not in (int, float) or not 0 < cpu < float("inf")
            or type(memory) is not int or memory <= 0
            or type(pids) is not int or pids <= 0):
        return None
    return cpu_budget(cpu), memory, pids


def _impossible_budget(
    limits: tuple[Fraction, int, int] | None, memory: int, cpus: Fraction | float,
) -> str | None:
    if limits is None:
        return None
    max_cpu, max_memory, max_pids = limits
    if cpus > max_cpu:
        return "CPU budget exceeds Broker maximum"
    if memory > max_memory:
        return "memory budget exceeds Broker maximum"
    if RUN_PIDS_LIMIT > max_pids:
        return "PID budget exceeds Broker maximum"
    return None


def _fail_impossible_queued(run_id: str, snapshot: dict[str, Any] | None) -> bool:
    """Classify a queued request without launching a worker or using an advisory snapshot."""
    from mcp_lab.broker import query_broker_capacity

    with _locked_run(run_id) as (directory, run):
        if run["status"] != "queued":
            return False
        _clear_dispatch_wait(run)
        if run.get("beads_admission") and _wait_for_beads(directory, run, defer=True):
            return False
        memory, cpus = _run_budgets(run)
        reason = _impossible_budget(_broker_hard_limits(snapshot), memory, cpus)
        if reason is None:
            return False
        run["status"] = "failed"
        run["error"] = f"resource request is impossible: {reason}"
        _save(directory, run)
        return True


def _broker_dispatch_budget(snapshot: dict[str, Any]) -> tuple[int, Fraction, int] | None:
    """Use exact remaining aggregate budgets rather than standard-Worker equivalents."""
    available = snapshot.get("available")
    if not isinstance(available, dict):
        return None
    workers, cpus, memory, pids = (
        available.get(key) for key in ("workers", "cpus", "memory_bytes", "pids")
    )
    if (
        (workers is not None and (type(workers) is not int or workers < 0))
        or any(type(value) is not int or value < 0 for value in (memory, pids))
        or not isinstance(cpus, (int, float)) or isinstance(cpus, bool)
        or not 0 <= cpus < float("inf")
    ):
        return None
    pid_slots = pids // RUN_PIDS_LIMIT
    return (pid_slots if workers is None else min(workers, pid_slots)), cpu_budget(cpus), memory


def _backfill_limit() -> int:
    name = "MCP_LAB_WORKER_BACKFILL_LIMIT"
    try:
        limit = int(os.environ.get(name) or "0")
        if limit >= 0:
            return limit
    except ValueError:
        pass
    raise ValueError(f"{name} must be a non-negative integer")


def work_queue(
    *, once: bool = False, admit: Callable[[], dict[str, Any] | None] | None = None,
    jobs: int = 0, capacity: Callable[[], ResourceReport] | None = None,
) -> int:
    """Process isolated runs under one coordinator.

    ``jobs`` is the operator's desired maximum: 0 (the default) is purely
    resource-derived; a positive integer caps concurrency, but admission
    control still bounds it by the available resources. Each actively
    executing run gets one OS thread — queued runs get none — and the
    effective concurrency is recomputed from a resource report every
    dispatch cycle, so capacity grows and shrinks without restarting the
    coordinator. A run that does not fit is skipped without blocking the
    queue behind it and regains deferred priority on the next cycles when
    its requested resources become available. An opt-in backfill limit lets
    some active workers finish without refilling their slots so a CPU-blocked
    job can start. The coordinator keeps a
    reservation ledger of running and starting runs: CPU quota is static;
    memory and disk reservations expire when fresh reports reflect usage.
    Individual CPU, memory and timeout budgets are passed to each worker
    container. SIGINT/SIGTERM stop new dispatch, let in-flight runs finish
    and release the worker lock.
    """
    import queue as _queue
    import signal
    import sys
    import threading
    from collections import OrderedDict
    from itertools import chain
    from mcp_lab.broker import query_broker_capacity

    from mcp_lab.resources import controller_fd_slots
    backfill_limit = _backfill_limit()
    fd_slots = controller_fd_slots()
    desired = _validate_slot_count(jobs)
    slot_limit = min(fd_slots, desired or fd_slots)
    probe = capacity if capacity is not None else (lambda: report(private_state_dir()))

    stopping = False

    def request_stop(signum, frame):
        nonlocal stopping
        stopping = True

    previous_handlers: dict[Any, Any] = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[sig] = signal.signal(sig, request_stop)
    except ValueError:
        previous_handlers = {}

    busy_cycles = 0
    busy_reported = False

    def _await_barrier(exc: StateBusy) -> None:
        """Wait out another process's exclusive maintenance barrier.

        A backup, restore or store migration holds the registry barrier for as
        long as it runs. Ending the coordinator on a busy barrier restarts the
        Core container for the whole duration of a backup, so the queue waits
        and retries; a one-shot run gives up after a bounded number of waits.
        """
        nonlocal busy_cycles, busy_reported
        busy_cycles += 1
        if once and busy_cycles >= _BUSY_RETRY_LIMIT:
            raise exc
        if not busy_reported:
            busy_reported = True
            print(f"worker: {exc}; waiting for the maintenance barrier", file=sys.stderr)
        time.sleep(_BUSY_RETRY_SECONDS)

    def _queue_scan() -> tuple[dict[str, Any] | None, Iterator[dict[str, Any]]]:
        """Take the recoverable queue scan, retrying through a busy barrier."""
        while True:
            try:
                remaining = iter(run_store.recoverable_runs())
                return next(remaining, None), remaining
            except StateBusy as exc:
                _await_barrier(exc)

    def _capacity_report() -> ResourceReport:
        """Read the resource report, retrying through a busy barrier."""
        while True:
            try:
                return probe()
            except StateBusy as exc:
                _await_barrier(exc)

    def execute(run_id: str) -> bool:
        try:
            run = resume_run(run_id, None, None, recover=True)
            if run["status"] == "failed":
                print(f"{run_id}: verification failed; see workflow status", file=sys.stderr)
                return True
        except RunBusyError:
            pass
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"{run_id}: {exc}", file=sys.stderr)
            return True
        return False

    completions: "_queue.SimpleQueue" = _queue.SimpleQueue()
    active: dict[str, tuple[int, Fraction | float, float]] = {}  # run_id -> (memory, CPUs, reservation expiry)
    threads: set[threading.Thread] = set()

    def worker(run_id: str) -> None:
        try:
            outcome: Any = execute(run_id)
        except BaseException as exc:  # an interruption must surface, not vanish
            outcome = exc
        finally:
            threads.discard(threading.current_thread())
            completions.put((run_id, outcome))

    failed = 0
    scan: Iterator[dict[str, Any]] | None = None
    scan_done = False
    # Budgets belong to the immutable submission. Keep just the pair for
    # deferred IDs. Admission limits and actual run status are still rechecked.
    deferred: OrderedDict[str, tuple[int, Fraction | float]] = OrderedDict()
    cpu_priority: tuple[str, int] | None = None  # waiting run ID, remaining backfills
    next_admission = 0.0
    busy_cycle = False  # a busy maintenance barrier ended this cycle early
    try:
        with _exclusive_operation(
            private_state_dir() / "worker.lock", "the Docker queue already has a worker"
        ):
            while True:
                # Release the reservations of completed runs.
                while True:
                    try:
                        run_id, outcome = completions.get_nowait()
                    except _queue.Empty:
                        break
                    active.pop(run_id, None)
                    deferred.pop(run_id, None)
                    if isinstance(outcome, BaseException):
                        raise outcome
                    failed |= outcome

                # Refill the queue scan when exhausted.
                if scan is None and not stopping and not (once and scan_done):
                    first, remaining = _queue_scan()
                    if first is None and admit is not None and time.monotonic() >= next_admission:
                        try:
                            first = admit()
                        except StateBusy as exc:
                            _await_barrier(exc)
                        except (OSError, ValueError, RuntimeError) as exc:
                            failed = True
                            print(f"Beads intake: {exc}", file=sys.stderr)
                        if first is None:
                            next_admission = time.monotonic() + _BEADS_RECHECK_SECONDS
                    if first is None:
                        scan_done = True
                    else:
                        scan = chain((first,), remaining)

                # Dispatch as far as the available resources allow; deferred
                # runs are reconsidered even when the queue scan is exhausted.
                if not stopping and (scan is not None or deferred):
                    current = _capacity_report()
                    slots = slot_limit
                    if current.memory_bytes is None or current.disk_bytes is None:
                        slots = min(slots, 1)
                    slots -= len(active)
                    cpu = cpu_budget(1 if current.cpu_slots is None else max(0, current.cpu_slots))
                    memory = (
                        RUN_MEMORY_BYTES if current.memory_bytes is None
                        else max(0, current.memory_bytes)
                    )
                    disk = (
                        RUN_DISK_BYTES if current.disk_bytes is None
                        else max(0, current.disk_bytes)
                    )
                    # The CPU report is a quota, not an idle-CPU measurement.
                    # Only memory and disk reflect usage after the report lag.
                    used_cpu = Fraction(0)
                    used_memory = 0
                    if active:
                        now = time.monotonic()
                        for budget, cpus, expiry in active.values():
                            used_cpu += cpus
                            used_memory += budget
                            if now < expiry:
                                memory -= budget
                                disk -= RUN_DISK_BYTES
                    cpu -= used_cpu
                    # Broker availability is for NEW workers, already net of
                    # admitted runs. Intersect it with the remaining local
                    # budget, never subtract active runs from it again.
                    snapshot = query_broker_capacity()
                    if snapshot is not None and snapshot.get("status") == "ok":
                        exact = _broker_dispatch_budget(snapshot)
                        if exact is not None:
                            broker_slots, broker_cpu, broker_memory = exact
                            slots = min(slots, broker_slots)
                            cpu = min(cpu, broker_cpu)
                            memory = min(memory, broker_memory)
                        else:
                            legacy = snapshot.get("effective_worker_slots")
                            if type(legacy) is int and legacy >= 0:
                                slots = min(slots, legacy)
                    hard_limits = _broker_hard_limits(snapshot)
                    if hard_limits is not None:
                        # A slow checkout may still be staging when we poll
                        # again. Count it against totals, not free capacity.
                        max_cpu, max_memory, max_pids = hard_limits
                        cpu = min(cpu, max_cpu - used_cpu)
                        memory = min(memory, max_memory - used_memory)
                        slots = min(slots, max_pids // RUN_PIDS_LIMIT - len(active))
                        workers = snapshot["limits"].get("max_concurrent_workers")
                        if type(workers) is int and workers > 0:
                            slots = min(slots, workers - len(active))
                    # A necessary CPU bound if our active allocations were
                    # released; external reservations can still prevent a fit.
                    cpu_after_drain = cpu + used_cpu
                    rejected: set[str] = set()
                    # Retry larger runs first, permitting a bounded number of
                    # refills while CPU is fragmented by our own active work.
                    skipped: OrderedDict[str, tuple[int, Fraction | float]] = OrderedDict()
                    while not stopping:
                        # No profile can fit. Leave the paged scan positioned
                        # for refill instead of reading every waiting budget.
                        # With no active work still classify hard impossibilities.
                        exhausted = slots <= 0 or cpu <= 0 or memory <= 0 or disk < RUN_DISK_BYTES
                        if exhausted and (active or hard_limits is None):
                            break
                        if deferred:
                            # Try previously skipped runs before the next page.
                            run_id, budgets = deferred.popitem(last=False)
                        elif scan is not None:
                            try:
                                request = next(scan)
                            except StateBusy as exc:
                                # The queue scan is unreadable while another
                                # process holds the barrier: retry this cycle,
                                # never report the queue as drained.
                                _await_barrier(exc)
                                busy_cycle = True
                                scan = None
                                break
                            except StopIteration:
                                scan = None
                                scan_done = True
                                break
                            run_id = request["id"]
                            if run_id in skipped or run_id in active or run_id in rejected:
                                continue
                            budgets = _run_budgets(request)
                        else:
                            break
                        budget, cpus = budgets
                        has_priority = cpu_priority is not None and cpu_priority[0] == run_id
                        if _impossible_budget(hard_limits, budget, cpus) is not None:
                            if has_priority:
                                cpu_priority = None
                            try:
                                if _fail_impossible_queued(run_id, snapshot):
                                    rejected.add(run_id)
                                    failed = True
                                    continue
                            except StateBusy as exc:
                                _await_barrier(exc)
                                busy_cycle = True
                                scan = None
                                break
                            except RunBusyError:
                                pass
                            except (OSError, ValueError, RuntimeError) as exc:
                                failed = True
                                print(f"{run_id}: {exc}", file=sys.stderr)
                            # Stale/unknown limits or a busy run: never bypass
                            # the normal host and Broker admission gates.
                            skipped[run_id] = budgets
                            continue
                        can_drain_for_cpu = (
                            backfill_limit > 0 and not exhausted and bool(active)
                            and memory >= budget and cpu < cpus <= cpu_after_drain
                        )
                        if has_priority and not can_drain_for_cpu:
                            # Either it fits now, or draining cannot solve it.
                            cpu_priority = None
                        if can_drain_for_cpu and cpu_priority is None:
                            cpu_priority = run_id, backfill_limit
                        if cpu_priority == (run_id, 0):
                            # Only re-read readiness when it can pause dispatch.
                            try:
                                ready = run_store.ready_status(run_id)
                            except StateBusy as exc:
                                skipped[run_id] = budgets
                                _await_barrier(exc)
                                busy_cycle = True
                                scan = None
                                break
                            if ready == "queued":
                                skipped[run_id] = budgets
                                break
                            cpu_priority = None
                            if ready is None:
                                continue

                        if not exhausted and cpu >= cpus and memory >= budget:
                            active[run_id] = (
                                budget, cpus, time.monotonic() + _REPORT_LAG_SECONDS,
                            )
                            cpu -= cpus
                            memory -= budget
                            disk -= RUN_DISK_BYTES
                            slots -= 1
                            thread = threading.Thread(
                                target=worker, args=(run_id,),
                                name=f"mcp-lab-run-{run_id[:8]}",
                            )
                            threads.add(thread)
                            thread.start()
                            if cpu_priority is not None:
                                waiting, remaining = cpu_priority
                                cpu_priority = waiting, remaining - 1
                                if remaining == 1:
                                    # Recheck the waiting run before allowing
                                    # further refills, including in this batch.
                                    break
                        else:
                            # Skip without blocking the queue behind it.
                            skipped[run_id] = budgets
                            # A completion can make this profile fit. Refresh
                            # before walking a long tail against stale budgets.
                            if not completions.empty():
                                break
                    if not deferred:
                        deferred = skipped
                    else:
                        deferred.update(skipped)
                    if cpu_priority is not None:
                        # Keep its place when this cycle stopped partway
                        # through the deferred queue.
                        deferred.move_to_end(cpu_priority[0], last=False)

                if busy_cycle:
                    # A busy barrier is transient: retry the cycle rather than
                    # deciding that the queue drained or nothing can be dispatched.
                    busy_cycle = False
                    continue
                # Exit decisions.
                if (once or stopping) and not active:
                    return int(failed)
                if active:
                    try:
                        run_id, outcome = completions.get(timeout=0.5)
                    except _queue.Empty:
                        continue
                    active.pop(run_id, None)
                    deferred.pop(run_id, None)
                    if isinstance(outcome, BaseException):
                        raise outcome
                    failed |= outcome
                else:
                    busy_reported = False
                    time.sleep(1)
    finally:
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)
        for thread in list(threads):
            thread.join(timeout=30)
