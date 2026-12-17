"""Read task details from the pinned Beads CLI in one registered workspace."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mcp_lab._process import ProcessRunnerError, run_bounded_process
from mcp_lab.state import default_state_dir, guarded_operation, maintenance_lock, private_state_dir, resolve_workspace

TASK_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}")
_TASK_FIELDS = ("id", "title", "status", "priority", "issue_type", "assignee", "dependency_count", "dependent_count")
_BEADS_EXECUTABLE_CACHE: dict[tuple[Path, Path | None], Path | None] = {}


def _beads_executable(project_root: Path, manifest_path: Path | None) -> Path | None:
    """Pinned Beads executable, memoized per (root, manifest) so every read context
    does not re-run the full installed-binary SHA-256 verification."""
    key = (project_root, manifest_path)
    if key in _BEADS_EXECUTABLE_CACHE:
        return _BEADS_EXECUTABLE_CACHE[key]
    from mcp_lab.artifacts import component_install_status
    executable = component_install_status(project_root, "beads", manifest_path=manifest_path)
    _BEADS_EXECUTABLE_CACHE[key] = executable
    return executable


class BeadsReadError(ValueError):
    """A known bounded read failure; raw details must stay inside the server."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def _beads_environment(store: Path, temporary: str) -> dict[str, str]:
    return {
        "PATH": os.defpath, "HOME": temporary, "TMPDIR": temporary,
        "BEADS_DIR": str(store), "BD_DISABLE_METRICS": "1", "CI": "true",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    }


_WORKSPACE_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_MIGRATED_LOCAL_STORE = ".beads.migrated-recovery"


def _assert_private_directory(path: Path, *, create: bool = False) -> bool:
    if path.is_symlink():
        raise ValueError("MCP Lab Beads state must not contain symbolic links")
    if create:
        # Multiple workspaces may create the shared parent concurrently.
        # Treat the winner's mkdir as success, then verify the resulting inode.
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
    elif not path.exists():
        return False
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("MCP Lab Beads state directories must be owned, real and mode 0700")
    if stat.S_IMODE(info.st_mode) != 0o700:
        # A setgid state root propagates the setgid bit to new children; the
        # Beads directory itself must stay owner-only (mode 0700).
        os.chmod(path, 0o700)
    return True


def _existing_directory(path: Path, label: str) -> bool:
    """Distinguish absent metadata from unsafe or inaccessible metadata."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"{label} is not a real directory or is a symbolic link")
    return True


def _reject_competing_external_store(workspace_id: str) -> None:
    # Inspect only the registered workspace's known external location. Do not
    # initialize state, change modes or follow a link when a local store exists.
    state = default_state_dir()
    for path in (state, state / "beads", state / "beads" / workspace_id):
        if not _existing_directory(path, "MCP Lab external Beads path"):
            return
    raise ValueError(
        "both workspace-local and external Beads stores exist; "
        "reconcile the original history before using either store"
    )


def _workspace_store_details(workspace_id: str, root: Path) -> tuple[Path, bool]:
    if not isinstance(workspace_id, str) or not _WORKSPACE_ID.fullmatch(workspace_id):
        raise ValueError("a canonical registered workspace ID is required for Beads storage")
    local = root / ".beads"
    if _existing_directory(local, "the workspace .beads path"):
        _reject_competing_external_store(workspace_id)
        return local, False

    configured_state = default_state_dir().resolve(strict=False)
    if configured_state.is_relative_to(root):
        raise ValueError("MCP Lab state must be outside the selected workspace for external Beads storage")
    state = private_state_dir()
    store_root = state / "beads"
    if store_root.exists() or store_root.is_symlink():
        _assert_private_directory(store_root)
    store = store_root / workspace_id
    if store.exists() or store.is_symlink():
        _assert_private_directory(store)
    return store, True


def _external_store_is_valid(store: Path) -> bool:
    return (
        not store.is_symlink()
        and store.is_dir()
        and not (store / "embeddeddolt").is_symlink()
        and (store / "embeddeddolt").is_dir()
        and not (store / "config.yaml").is_symlink()
        and (store / "config.yaml").is_file()
    )


def _external_store_ready_marker(workspace_id: str) -> Path:
    return private_state_dir() / f"beads-{workspace_id}.ready"


def _external_store_is_initialized(store: Path, workspace_id: str) -> bool:
    return _external_store_is_valid(store) and _external_store_is_ready_marker_valid(workspace_id)


def _external_store_is_ready_marker_valid(workspace_id: str) -> bool:
    marker = _external_store_ready_marker(workspace_id)
    try:
        info = marker.lstat()
    except OSError:
        return False
    expected = b"mcp-lab-beads-store-v1"
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
        or info.st_size != len(expected)
    ):
        return False
    try:
        return marker.read_bytes() == expected
    except OSError:
        return False


def _write_external_store_ready_marker(workspace_id: str) -> None:
    marker = _external_store_ready_marker(workspace_id)
    flags = (
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        descriptor = os.open(marker, flags, 0o600)
    except FileExistsError:
        if _external_store_is_ready_marker_valid(workspace_id):
            return
        # Recover an interrupted marker write, but never replace a symlink,
        # hardlink, foreign-owned file or a file with broader permissions.
        try:
            info = marker.lstat()
        except OSError as exc:
            raise ValueError("Beads workspace readiness marker is invalid") from exc
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError("Beads workspace readiness marker is invalid")
        marker.unlink()
        descriptor = os.open(marker, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(b"mcp-lab-beads-store-v1")
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        marker.unlink(missing_ok=True)
        raise


@contextmanager
def _workspace_store_lock(
    workspace_id: str, *, exclusive: bool = True, create: bool = True,
) -> Iterator[bool]:
    """Coordinate store initialization and use across threads and local processes."""
    if not isinstance(workspace_id, str) or not _WORKSPACE_ID.fullmatch(workspace_id):
        raise ValueError("a canonical registered workspace ID is required for Beads storage")
    lock_path = private_state_dir() / f"beads-{workspace_id}.lock"
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    if create:
        flags |= os.O_CREAT
    try:
        descriptor = os.open(lock_path, flags, 0o600)
    except FileNotFoundError:
        if create:
            raise
        # Read-only callers never create persistent lock state. Report a
        # missing lock so a reader can re-check if provisioning races this open.
        yield False
        return
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise PermissionError("Beads workspace lock must be an owner-only regular file")
        fcntl.flock(descriptor, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            yield True
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def workspace_store_path(workspace_id: str, workspace_root: Path | None = None) -> Path:
    """Resolve the existing project-local or external per-workspace Beads store."""
    _, root = resolve_workspace(workspace_id)
    if workspace_root is not None and Path(workspace_root) != root:
        raise ValueError("workspace root changed while resolving its Beads store")
    store, external = _workspace_store_details(workspace_id, root)
    if external and store.exists() and not _external_store_is_valid(store):
        raise ValueError("external Beads store is not initialized or initialization is still in progress")
    return store


def _workspace_prefix(name: str) -> str:
    prefix = re.sub(r"[^a-z0-9]+", "", name.casefold())[:16]
    return prefix if prefix and prefix[0].isalpha() else "workspace"


def ensure_workspace_store(
    project_root: Path, workspace_id: str, *, manifest_path: Path | None = None,
) -> Path:
    """Provision one external Beads store on first write without touching the source checkout."""
    _, root = resolve_workspace(workspace_id)
    store, external = _workspace_store_details(workspace_id, root)
    if not external:
        return store
    # The common path skips the per-workspace provisioning flock. The caller's
    # shared maintenance barrier still prevents backup/restore from racing writes.
    if _external_store_is_initialized(store, workspace_id):
        return store

    # Lock order is always maintenance barrier -> workspace provisioning lock.
    # Backup/restore takes the exclusive maintenance barrier first, so it cannot
    # observe or snapshot a store while its first native initialization is active.
    with maintenance_lock():
        with _workspace_store_lock(workspace_id):
            workspace, root = resolve_workspace(workspace_id)
            store, external = _workspace_store_details(workspace_id, root)
            if not external:
                return store
            if _external_store_is_initialized(store, workspace_id):
                return store
            # Upgrade a valid pre-marker store once under the same lock. The
            # readiness receipt is written only after native initialization is complete.
            if _external_store_is_valid(store):
                _write_external_store_ready_marker(workspace_id)
                return store
            # The migration's atomic rename puts the original history here.
            # If it stopped before installing its copy, absence is not a new workspace.
            try:
                (root / _MIGRATED_LOCAL_STORE).lstat()
            except FileNotFoundError:
                pass
            else:
                raise ValueError(
                    "the workspace has quarantined Beads history; recover its store before initializing a replacement"
                )
            if store.exists() and any(store.iterdir()):
                raise ValueError("external Beads store is incomplete; refusing to initialize over existing data")
            from mcp_lab.artifacts import component_install_status

            executable = component_install_status(project_root, "beads", manifest_path=manifest_path)
            if executable is None:
                raise ValueError("pinned Beads is not installed; run components install beads")
            _assert_private_directory(store.parent, create=True)
            _assert_private_directory(store, create=True)
            with tempfile.TemporaryDirectory(prefix="beads-init-", dir=private_state_dir()) as temporary:
                environment = _beads_environment(store, temporary)
                environment["BD_NON_INTERACTIVE"] = "1"
                result = run_bounded_process(
                    [
                        str(executable), "init", "--sandbox", "--quiet", "--stealth",
                        "--skip-agents", "--skip-hooks", "--non-interactive",
                        "--init-if-missing", "--prefix", _workspace_prefix(workspace.name),
                    ],
                    cwd=Path(temporary),
                    environment=environment,
                    timeout_seconds=120,
                    max_total_output_bytes=1024 * 1024,
                )
                if result.returncode:
                    detail = (getattr(result, "stderr", "") or result.stdout)[-1000:]
                    raise ValueError(
                        f"Beads workspace initialization failed (exit {result.returncode}): {detail or 'no diagnostic output'}"
                    )
            if not _external_store_is_valid(store):
                raise RuntimeError("Beads initialization completed without a valid embedded Dolt store and config")
            _persist_issue_prefix(store, _workspace_prefix(workspace.name))
            _write_external_store_ready_marker(workspace_id)
            return store


@contextmanager
def _reader(
    project_root: Path, workspace_id: str, manifest_path: Path | None,
) -> Iterator[Callable[..., Any]]:
    from mcp_lab.artifacts import component_install_status

    _, root = resolve_workspace(workspace_id)
    with maintenance_lock():
        while True:
            # A missing per-workspace lock is a no-op: read-only discovery
            # never creates workspace lock state for an uninitialized store.
            with _workspace_store_lock(workspace_id, exclusive=False, create=False) as locked:
                executable = _beads_executable(project_root, manifest_path)
                try:
                    store = workspace_store_path(workspace_id, root)
                except ValueError as exc:
                    raise BeadsReadError(str(exc), code="metadata_unsafe") from exc
                if store.is_symlink() or not store.is_dir():
                    raise BeadsReadError("the workspace has no initialized Beads store; the first task creation provisions one", code="metadata_missing")
                lock_path = private_state_dir() / f"beads-{workspace_id}.lock"
                if not locked and (lock_path.exists() or lock_path.is_symlink()):
                    # Provisioning may have created its lock just after our
                    # first O_NOFOLLOW open returned ENOENT. Re-open and share it.
                    continue
                executable = component_install_status(project_root, "beads", manifest_path=manifest_path)
                if executable is None:
                    raise BeadsReadError("pinned Beads is not installed; run components install beads", code="component_missing")
                with tempfile.TemporaryDirectory(prefix="beads-view-", dir=private_state_dir()) as temporary:
                    environment = _beads_environment(store, temporary)

                    def read(*arguments: str) -> Any:
                        try:
                            result = run_bounded_process(
                                [str(executable), "--readonly", "--sandbox", *arguments],
                                cwd=root, environment=environment, timeout_seconds=30,
                                max_total_output_bytes=1024 * 1024,
                            )
                        except ProcessRunnerError as exc:
                            code = {"timeout": "timeout", "output_limit": "output_limit", "start": "start_failed"}.get(exc.kind, "operation_failed")
                            raise BeadsReadError(str(exc), code=code) from exc
                        if result.returncode:
                            detail = (getattr(result, "stderr", "") or result.stdout)[-500:]
                            raise BeadsReadError(
                                f"Beads {arguments[0]} could not read tasks "
                                f"(exit {result.returncode}): {detail or 'no diagnostic output'}",
                                code="native_read_failed",
                            )
                        try:
                            return json.loads(result.stdout)
                        except (json.JSONDecodeError, RecursionError) as exc:
                            raise BeadsReadError("Beads did not return valid task JSON", code="invalid_output") from exc

                    yield read
                    return


def _has_completion_receipt(task: dict[str, Any], reason: str) -> bool:
    """Accept a legacy receipt or the exact final appended receipt line."""
    notes = task.get("notes")
    return task.get("close_reason") == reason or (
        isinstance(notes, str) and (notes == reason or notes.endswith("\n" + reason))
    )


def _require_local_publication_evidence(workspace: Path, receipt: dict[str, Any]) -> None:
    """Check the exact artifact before a fresh native close, without editing Git."""
    from mcp_lab.workspace_files import WorkspaceFileError, _git

    commit = receipt["commit_sha"]
    try:
        tree_and_parents = _git(
            workspace, "--no-replace-objects", "show", "-s", "--format=%T%n%P",
            "--no-notes", "--no-show-signature", commit, "--", max_output=4096,
        ).splitlines()
        if tree_and_parents == [receipt["tree_sha"], receipt["base_commit"]]:
            # A matching branch is the usual receipt. After a successful local
            # fast-forward the branch may have been cleaned up, but HEAD still
            # retains the exact reviewed commit. Never infer a provider merge.
            try:
                ref = f"refs/heads/{receipt['branch']}"
                if _git(workspace, "--no-replace-objects", "show-ref", "--verify", "--hash",
                        ref, max_output=4096).strip() == commit:
                    return
            except WorkspaceFileError:
                pass
            head = _git(workspace, "--no-replace-objects", "show-ref", "--verify", "--hash", "HEAD",
                        max_output=4096).strip()
            _git(workspace, "--no-replace-objects", "merge-base", "--is-ancestor", commit, head,
                 max_output=4096)
            return
    except WorkspaceFileError:
        pass
    raise ValueError("local publication evidence changed; inspect the recorded branch and commit before closing")


@guarded_operation
def complete_run(
    run_id: str, *, require_beads_attempt: str | None = None,
) -> dict[str, Any]:
    """Close the originating task with a retry-safe reviewed run receipt.

    The close is a native CAS update guarded by the run's ownership
    principal (Beads exits 13 when the precondition no longer holds and
    writes nothing), so a handoff between the check and the write can
    never be overwritten. The receipt is appended to the task notes and stored in
    the Beads audit trail under the owner's actor identity.
    """
    from mcp_lab.artifacts import component_install_status
    from mcp_lab.orchestrator import _locked_run, _save

    with _locked_run(run_id) as (directory, run):
        if require_beads_attempt is not None:
            current = run.get("beads_attempt")
            if not isinstance(current, str) or current != require_beads_attempt:
                raise ValueError("the attempt is no longer current; re-claim the task")
        admission = run.get("beads_admission")
        task_id = run.get("beads_task")
        review = run.get("review") or {}
        if not admission or not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise ValueError("the run was not admitted from a Beads task")
        if run["status"] != "verified" or review.get("decision") != "approved":
            raise ValueError("the Beads outcome requires verification and an approved review")
        tree = review.get("verified_tree")
        if not isinstance(tree, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree):
            raise ValueError("the approved review does not identify a valid tree")
        attempts = run.get("attempts") or []
        if not attempts or attempts[-1].get("verified_tree") != tree:
            raise ValueError("the review does not match the latest verified tree")
        base_commit = run.get("base_commit")
        if not isinstance(base_commit, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base_commit):
            raise ValueError("the run does not contain a valid base commit")
        workspace_id = run.get("workspace_id")
        if not isinstance(workspace_id, str) or not workspace_id:
            raise ValueError("the run does not identify a workspace")
        reason = f"MCP Lab run {run_id} base {base_commit} tree {tree}"
        local_publication = run.get("local_publication")
        local_receipt = None
        if local_publication is not None:
            if (
                not isinstance(local_publication, dict)
                or local_publication.get("base_commit") != base_commit
                or local_publication.get("tree_sha") != tree
                or local_publication.get("attempt_id") != attempts[-1].get("id")
                or local_publication.get("workspace_id") != workspace_id
                or local_publication.get("status") != "published"
                or local_publication.get("branch") != (
                    f"mcp-lab/run-{run_id}-attempt-{attempts[-1].get('id')}"
                )
                or local_publication.get("worktree_modified") is not False
                or local_publication.get("index_modified") is not False
                or local_publication.get("conflicts_checked") is not True
                or not isinstance(local_publication.get("commit_sha"), str)
                or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", local_publication["commit_sha"])
            ):
                raise ValueError("the local publication receipt does not match the current verified attempt")
            local_receipt = {
                "workspace_id": workspace_id,
                "attempt_id": local_publication["attempt_id"],
                "branch": local_publication["branch"],
                "commit_sha": local_publication["commit_sha"],
                "base_commit": base_commit,
                "tree_sha": tree,
            }
            reason += f" local branch {local_receipt['branch']} commit {local_receipt['commit_sha']}"
        receipt = {
            "task_id": task_id,
            "reason": reason,
            "base_commit": base_commit,
            "verified_tree": tree,
        }
        if local_receipt is not None:
            receipt["local_publication"] = local_receipt
        previous = run.get("beads_outcome")
        if previous is not None and previous != receipt:
            raise ValueError("the run already has a different Beads outcome")

        project_root = Path(admission["root"])
        manifest = Path(admission["manifest"]) if admission["manifest"] else None
        _, workspace = resolve_workspace(run["workspace_id"])
        if str(workspace) != run["workspace_path"]:
            raise ValueError("registered workspace path changed after the run started")
        with maintenance_lock(), _workspace_store_lock(run["workspace_id"], exclusive=False):
            store = workspace_store_path(run["workspace_id"], workspace)
            if store.is_symlink() or not store.is_dir():
                raise ValueError("the run's Beads store is missing or unavailable")
            executable = component_install_status(project_root, "beads", manifest_path=manifest)
            if executable is None:
                raise ValueError("pinned Beads is not installed; run components install beads")
            principal = run.get("beads_principal")
            guarded = isinstance(principal, str)

            with tempfile.TemporaryDirectory(prefix="beads-update-", dir=private_state_dir()) as temporary:
                environment = _beads_environment(store, temporary)

                def command(*arguments: str) -> Any:
                    result = run_bounded_process(
                        [str(executable), "--sandbox", *arguments],
                        cwd=workspace, environment=environment, timeout_seconds=30,
                        max_total_output_bytes=1024 * 1024,
                    )
                    if result.returncode:
                        detail = (getattr(result, "stderr", "") or result.stdout)[-500:]
                        raise ValueError(
                            f"Beads {arguments[0]} failed "
                            f"(exit {result.returncode}): {detail or 'no diagnostic output'}"
                        )
                    return json.loads(result.stdout) if "--json" in arguments else None

                task = _exact_task(command, task_id)
                if task.get("status") == "closed":
                    if not _has_completion_receipt(task, reason):
                        raise ValueError("Beads task was closed with a different outcome")
                else:
                    if previous is not None:
                        raise ValueError("the Beads task was reopened after the recorded outcome")
                    from mcp_lab.openspec import check_spec_evidence

                    check_spec_evidence(run)
                    if local_receipt is not None:
                        _require_local_publication_evidence(workspace, local_receipt)
                    if guarded:
                        result = run_bounded_process(
                            [
                                str(executable), "--sandbox", "--actor", principal,
                                "update", task_id,
                                "--if-assignee", principal, "--if-status", "in_progress",
                                "--status", "closed", "--append-notes", reason, "--json",
                            ],
                            cwd=workspace, environment=environment, timeout_seconds=30,
                            max_total_output_bytes=1024 * 1024,
                        )
                        if result.returncode == 13:
                            raise OwnershipError(
                                "the task ownership was transferred before completion"
                            )
                        if result.returncode:
                            detail = (getattr(result, "stderr", "") or result.stdout)[-500:]
                            raise ValueError(
                                f"Beads update failed (exit {result.returncode}): "
                                f"{detail or 'no diagnostic output'}"
                            )
                    else:
                        command("close", task_id, "--reason", reason)
                    task = _exact_task(command, task_id)
                    if task.get("status") != "closed" or not _has_completion_receipt(task, reason):
                        raise RuntimeError("Beads did not confirm the requested outcome")
        if previous is None:
            run["beads_outcome"] = receipt
            _save(directory, run)
        return run

def _ready(read: Callable[..., Any]) -> list[dict[str, Any]]:
    # Beads 1.3.4 rejects combining its ready query with an ID filter.
    rows = read("ready", "--brief", "--limit", "0", "--json")
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("id"), str) and TASK_ID.fullmatch(row["id"])
        for row in rows
    ):
        raise BeadsReadError("Beads did not return a valid ready task list", code="invalid_output")
    return rows


def _exact_task(
    read: Callable[..., Any], task_id: str, *, include_dependents: bool = False,
) -> dict[str, Any]:
    extra = ("--include-dependents",) if include_dependents else ()
    records = read("show", task_id, "--json", "--brief-deps", *extra)
    if (
        not isinstance(records, list) or len(records) != 1
        or not isinstance(records[0], dict) or records[0].get("id") != task_id
    ):
        raise ValueError("Beads did not return the exact requested task ID")
    return records[0]


def _request(task: dict[str, Any]) -> str:
    title = task.get("title")
    description = task.get("description") or ""
    if not isinstance(title, str) or not title.strip() or not isinstance(description, str):
        raise ValueError("Beads did not return a valid task title and description")
    return "\n\n".join(part for part in (title.strip(), description.strip()) if part)


def next_request(
    project_root: Path, workspace_id: str, *, manifest_path: Path | None = None,
) -> tuple[str, str] | None:
    from mcp_lab.run_store import submitted_keys

    with _reader(project_root, workspace_id, manifest_path) as read:
        tasks = _ready(read)
        known = submitted_keys(workspace_id, [f"beads:{task['id']}" for task in tasks])
        candidates = [task for task in tasks if f"beads:{task['id']}" not in known]
        if not candidates:
            return None
        if not all(type(task.get("priority")) is int for task in candidates):
            raise ValueError("Beads did not return numeric task priorities")
        task_id = min(candidates, key=lambda task: (task["priority"], task["id"]))["id"]
        return task_id, _request(_exact_task(read, task_id))


def is_ready(
    project_root: Path, workspace_id: str, task_id: str, *, manifest_path: Path | None = None,
) -> bool:
    with _reader(project_root, workspace_id, manifest_path) as read:
        return any(item["id"] == task_id for item in _ready(read))


def list_ready(
    project_root: Path, workspace_id: str, *, manifest_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Bounded ready-task listing for agent discovery over MCP."""
    with _reader(project_root, workspace_id, manifest_path) as read:
        rows = _ready(read)
    return [
        {field: row[field] for field in ("id", "title", "status", "priority", "assignee") if field in row}
        for row in rows
    ]


def ready_request(
    project_root: Path, workspace_id: str, task_id: str, *, manifest_path: Path | None = None,
) -> str:
    from mcp_lab.run_store import find_submission

    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    previous = find_submission(workspace_id, f"beads:{task_id}")
    if previous is not None and previous.get("beads_task") == task_id:
        # A reply may have been lost and the task may have since left the ready list.
        # start_run still verifies the rest of the original submission.
        return previous["request"]
    with _reader(project_root, workspace_id, manifest_path) as read:
        if not any(item["id"] == task_id for item in _ready(read)):
            raise ValueError(f"Beads task {task_id} is missing or not ready")
        return _request(_exact_task(read, task_id))


def inspect_task(
    project_root: Path, workspace_id: str, task_id: str, *, manifest_path: Path | None = None,
    text_field: str | None = None, text_offset: int = 0, text_limit: int = 2000,
) -> dict[str, Any]:
    view, _ = _task_with_submission(
        project_root, workspace_id, task_id, manifest_path=manifest_path,
        text_field=text_field, text_offset=text_offset, text_limit=text_limit,
    )
    return view


def _task_with_submission(
    project_root: Path, workspace_id: str, task_id: str, *, manifest_path: Path | None = None,
    text_field: str | None = None, text_offset: int = 0, text_limit: int = 2000,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return the public Bead view and internal receipt from the same observation."""
    from mcp_lab.run_store import find_submission

    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    with _reader(project_root, workspace_id, manifest_path) as read:
        entry = _exact_task(read, task_id, include_dependents=True)
    task = _task_projection(entry, detailed=True)
    for direction in ("dependencies", "dependents"):
        task.setdefault(direction, [])
    text = None
    if text_field is not None:
        text = _task_text(entry, text_field, text_offset, text_limit)
    elif text_offset != 0 or text_limit != 2000:
        raise ValueError("select description or notes before setting text pagination")
    record = find_submission(workspace_id, f"beads:{task_id}")
    run = None
    if record is not None and record.get("beads_task") != task_id:
        record = None
    if record is not None:
        run = {
            "id": record["id"], "status": record["status"], "attempts": len(record["attempts"]),
            "spec_change": record.get("spec_change"),
            "pull_request": (record.get("delivery") or {}).get("pull_request"),
            "local_publication": record.get("local_publication"),
        }
        if record.get("dispatch_wait"):
            run["dispatch_wait"] = record["dispatch_wait"]
    result = {"task": task, "run": run}
    if text is not None:
        result["text"] = text
    return result, record


@contextmanager
def _writer(
    project_root: Path, workspace_id: str, manifest_path: Path | None,
    *, exclusive: bool = False,
) -> Iterator[Callable[..., Any]]:
    """Use a shared workspace lock, or exclusive for text read-modify-write."""
    from mcp_lab.artifacts import component_install_status

    with maintenance_lock():
        ensure_workspace_store(project_root, workspace_id, manifest_path=manifest_path)
        _, root = resolve_workspace(workspace_id)
        with _workspace_store_lock(workspace_id, exclusive=exclusive):
            store = workspace_store_path(workspace_id, root)
            executable = component_install_status(project_root, "beads", manifest_path=manifest_path)
            if executable is None:
                raise ValueError("pinned Beads is not installed; run components install beads")
            with tempfile.TemporaryDirectory(prefix="beads-write-", dir=private_state_dir()) as temporary:
                environment = _beads_environment(store, temporary)

                def run(*arguments: str) -> tuple[int, str, str]:
                    result = run_bounded_process(
                        [str(executable), "--sandbox", *arguments],
                        cwd=root, environment=environment, timeout_seconds=30,
                        max_total_output_bytes=1024 * 1024,
                    )
                    return result.returncode, result.stdout, getattr(result, "stderr", "")

                yield run


class OwnershipError(ValueError):
    """A native Beads ownership operation could not complete."""


def _owned_issue(run: Callable[..., Any], task_id: str) -> dict[str, Any]:
    code, out, err = run("show", task_id, "--json", "--brief-deps")
    if code:
        raise OwnershipError(
            f"Beads task {task_id} could not be read (exit {code}): "
            f"{(err or out)[-500:] or 'no diagnostic output'}"
        )
    try:
        records = json.loads(out)
    except ValueError as exc:
        raise OwnershipError("Beads did not return valid task JSON") from exc
    if (
        not isinstance(records, list) or len(records) != 1
        or not isinstance(records[0], dict) or records[0].get("id") != task_id
    ):
        raise OwnershipError("Beads did not return the exact requested task ID")
    return records[0]


def _require_ready_for_claim(run: Callable[..., Any], task_id: str) -> None:
    """Use native readiness, not just status: bd --claim ignores live blockers."""
    def read(*args: str) -> Any:
        code, out, _ = run("--readonly", *args)
        if code:
            raise OwnershipError("Beads readiness could not be checked; inspect dev_tasks")
        try:
            return json.loads(out)
        except ValueError as exc:
            raise OwnershipError("invalid Beads readiness response") from exc

    if not any(item["id"] == task_id for item in _ready(read)):
        raise OwnershipError("Beads task is not ready; check dependencies with dev_context")


def claim(
    project_root: Path, workspace_id: str, task_id: str, principal: str, *,
    manifest_path: Path | None = None,
    allow_same_owner: bool = True,
) -> dict[str, Any]:
    """Own a Beads task for one principal with the native claim primitive.

    The claim is atomic: concurrent claimants converge on one owner. A claim
    that fails because the ownership lease expired is reclaimed first, so an
    abandoned task transfers on the next attempt. Returns the ownership
    status and the current owner principal.
    """
    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    if not isinstance(principal, str) or not principal:
        raise ValueError("a claim principal is required")
    # Keep dependency and status changes out of the readiness/claim window.
    # An existing owner has already left the ready list. Only a logical
    # session (not a shared channel) can renew its own live claim.
    with _writer(project_root, workspace_id, manifest_path, exclusive=True) as run:
        issue = _owned_issue(run, task_id)
        active = issue.get("status") == "in_progress" and bool(issue.get("assignee"))
        if not active:
            _require_ready_for_claim(run, task_id)
        if not active or (allow_same_owner and issue["assignee"] == principal):
            code, _, _ = run("--actor", principal, "update", task_id, "--claim", "--json")
            if code == 0:
                return {"status": "claimed", "owner": principal,
                        "fresh": issue.get("status") == "open" and not issue.get("assignee")}
        if active:
            code, out, _ = run("reclaim", "--id", task_id, "--older-than", "0s", "--json")
            try:
                expired = code == 0 and json.loads(out).get("count") == 1
            except ValueError:
                expired = False
            if expired:
                _require_ready_for_claim(run, task_id)
                code, _, _ = run("--actor", principal, "update", task_id, "--claim", "--json")
                if code == 0:
                    return {"status": "reclaimed", "owner": principal, "fresh": True}
        issue = _owned_issue(run, task_id)
        if issue.get("status") == "in_progress" and issue.get("assignee"):
            return {"status": "claimed_by_agent", "owner": str(issue["assignee"]),
                    "lease_expires_at": issue.get("lease_expires_at")}
        raise OwnershipError(f"Beads task {task_id} is missing or not ready")


def heartbeat(
    project_root: Path, workspace_id: str, task_id: str, principal: str, *,
    manifest_path: Path | None = None,
) -> bool:
    """Refresh the owner's native lease; False when ownership transferred."""
    with _writer(project_root, workspace_id, manifest_path) as run:
        code, _, _ = run("--actor", principal, "heartbeat", task_id, "--json")
        return code == 0


def release(
    project_root: Path, workspace_id: str, task_id: str, principal: str, *,
    manifest_path: Path | None = None,
    only_if_unbound: bool = False,
) -> None:
    """Release only this actor's claim. Never override another native owner."""
    if not TASK_ID.fullmatch(task_id) or not principal:
        raise ValueError("use a valid task and owner")
    with _writer(project_root, workspace_id, manifest_path, exclusive=True) as run:
        if only_if_unbound:
            from mcp_lab.run_store import find_submission

            if find_submission(workspace_id, f"beads:{task_id}") is not None:
                return
            current = _owned_issue(run, task_id)
            if current.get("status") != "in_progress" or current.get("assignee") != principal:
                return
        code, _, _ = run("--actor", principal, "unclaim", task_id, "--if-assignee", principal, "--json")
        if code:
            raise OwnershipError("native release failed after fencing the attempt; retry dev_claim")


def owner_of(
    project_root: Path, workspace_id: str, task_id: str, *,
    manifest_path: Path | None = None,
) -> str | None:
    """The principal holding the task's native ownership, or None."""
    with _writer(project_root, workspace_id, manifest_path) as run:
        issue = _owned_issue(run, task_id)
    if issue.get("status") == "in_progress" and issue.get("assignee"):
        return str(issue["assignee"])
    return None


def owned_request(
    project_root: Path, workspace_id: str, task_id: str, *,
    manifest_path: Path | None = None,
) -> str:
    """The run request for a task whose ownership was just claimed.

    Replays the recorded submission when one exists; otherwise reads the task
    itself. The claim adapter already checked readiness and ownership, so the
    ready list is not re-checked: a task reclaimed after a crash is still
    describable while its ownership transfers.
    """
    from mcp_lab.run_store import find_submission

    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    previous = find_submission(workspace_id, f"beads:{task_id}")
    if previous is not None and previous.get("beads_task") == task_id:
        return previous["request"]
    with _reader(project_root, workspace_id, manifest_path) as read:
        return _request(_exact_task(read, task_id))


# Agent-facing task authoring deliberately stays on the native Beads CLI.
# These helpers do not mirror task state into MCP Lab's SQLite database.
_TASK_STATUSES = {"open", "in_progress", "blocked", "deferred"}
_TASK_TYPES = {"bug", "task", "feature", "chore", "epic", "decision", "spike", "story", "milestone"}
_DEPENDENCY_TYPES = {"blocks", "parent-child", "conditional-blocks", "waits-for", "related", "discovered-from", "replies-to", "relates-to", "duplicates", "supersedes", "authored-by", "assigned-to", "approved-by", "attests", "tracks", "until", "caused-by", "validates", "delegated-from"}
_MAX_TASK_TEXT = 20_000
_MAX_TASK_TITLE = 256
MAX_REQUEST_CHARS = _MAX_TASK_TITLE + len("\n\n") + _MAX_TASK_TEXT


def _bounded_text(value: str, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{label} must contain 1-{maximum} characters")
    if "\x00" in value or any(ord(char) < 32 and char not in "\n\r\t" for char in value):
        raise ValueError(f"{label} contains unsupported control characters")
    return value.strip()


def _issue_prefix(store: Path) -> str:
    config = store / "config.yaml"
    try:
        info = config.lstat()
    except OSError as exc:
        raise ValueError("the Beads store needs a readable config.yaml with issue-prefix") from exc
    if not os.path.isfile(config) or config.is_symlink() or info.st_nlink != 1 or info.st_size > 16_384:
        raise ValueError("Beads config.yaml must be a private regular file")
    try:
        raw = config.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError("Beads config.yaml is not readable UTF-8") from exc
    match = re.search(r"(?m)^\s*issue-prefix\s*:\s*['\"]?([a-z][a-z0-9-]{0,30})['\"]?\s*(?:#.*)?$", raw)
    if match is None:
        raise ValueError("Beads config.yaml must declare a valid issue-prefix")
    return match.group(1)


def _persist_issue_prefix(store: Path, prefix: str) -> None:
    """bd 1.3.4 --prefix leaves config.yaml untouched; persist the prefix once."""
    config = store / "config.yaml"
    raw = ""
    if config.exists() or config.is_symlink():
        info = config.lstat()
        if config.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Beads config.yaml must be a private regular file")
        try:
            raw = config.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ValueError("Beads config.yaml is not readable UTF-8") from exc
    if re.search(r"(?m)^\s*issue-prefix\s*:", raw):
        return
    prefix_line = f'issue-prefix: "{prefix}"\n'
    if raw and not raw.endswith("\n"):
        prefix_line = "\n" + prefix_line
    descriptor = os.open(config, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
    try:
        os.write(descriptor, prefix_line.encode("utf-8"))
    finally:
        os.close(descriptor)


_TASK_PREVIEW_CHARS = 1000


def _text_value(task: dict[str, Any], field: str) -> str:
    value = task.get(field)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("Beads returned invalid task text")
    return value


def _text_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _task_text(task: dict[str, Any], field: str, offset: int, limit: int) -> dict[str, Any]:
    if field not in ("description", "notes"):
        raise ValueError("text_field must be description or notes")
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 3000:
        raise ValueError("text offset must be non-negative and limit from 1 to 3000")
    value = _text_value(task, field)
    if offset > len(value):
        raise ValueError("text offset exceeds task text length")
    end = min(offset + limit, len(value))
    return {"field": field, "content": value[offset:end], "offset": offset,
            "next_offset": end if end < len(value) else None,
            "length": len(value), "sha256": _text_digest(value)}


def _task_projection(
    task: dict[str, Any], *, detailed: bool = False, validate_only: bool = False,
) -> dict[str, Any]:
    result = {} if validate_only else {field: task[field] for field in _TASK_FIELDS if field in task}
    lease = task.get("lease_expires_at")
    if detailed and not validate_only and isinstance(lease, str) and len(lease) <= 40:
        result["lease_expires_at"] = lease
    for direction in ("dependencies", "dependents"):
        if direction not in task:
            continue
        links = task[direction]
        if not isinstance(links, list) or not all(isinstance(link, dict) for link in links):
            raise BeadsReadError("Invalid task relationships", code="invalid_output")
        if validate_only:
            continue
        # A native list can contain edge records, while show returns linked issues.
        allowed = ("id", "title", "status", "priority", "issue_type", "dependency_type",
                   "issue_id", "depends_on_id", "type")
        result[direction] = [{key: link[key] for key in allowed if key in link} for link in links]
    for field in ("description", "notes") if detailed else ("description",):
        if not detailed and field not in task:
            continue
        value = _text_value(task, field)
        if validate_only:
            value.encode("utf-8")  # Keep the digest's strict UTF-8 check on skipped rows.
            continue
        result[field] = value[:_TASK_PREVIEW_CHARS]
        result[field + "_truncated"] = len(value) > _TASK_PREVIEW_CHARS
        result[field + "_sha256"] = _text_digest(value)
        result[field + "_length"] = len(value)
    return result


def search_tasks(
    project_root: Path,
    workspace_id: str,
    query: str = "",
    *,
    limit: int = 20,
    offset: int = 0,
    brief: bool = False,
    manifest_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Search native Beads title/ID and description indexes for task deduplication."""
    if not isinstance(query, str) or len(query) > 256 or any(ord(c) < 32 for c in query):
        raise ValueError("task search query must be at most 256 printable characters")
    if type(limit) is not int or limit < 0 or type(offset) is not int or offset < 0:
        raise ValueError("task search limit and offset must be nonnegative integers")
    # Embedded bd only supports --offset with a proxy. Read a prefix and slice
    # after deduplication. Use bd's unlimited mode for counts beyond native int.
    stop = offset + limit if limit else 0
    count = str(stop if stop < 2**63 else 0)
    flags = ("--brief",) if brief else ()
    with _reader(project_root, workspace_id, manifest_path) as read:
        if query.strip():
            # An explicit flag keeps a search string starting with "-" as data.
            title_rows = read("search", "--query", query.strip(), "--status", "all", "--json", "--limit", count)
            description_rows = read(
                "list", "--all", "--desc-contains", query.strip(),
                "--json", "--flat", *flags, "--limit", count,
            )
            if any(
                not isinstance(result, list)
                or any(not isinstance(row, dict) for row in result)
                for result in (title_rows, description_rows)
            ):
                raise BeadsReadError("Beads did not return valid task search results", code="invalid_output")
            rows_by_id: dict[str, dict[str, Any]] = {}
            for row in [*title_rows, *description_rows]:
                task_id = row.get("id")
                if isinstance(task_id, str):
                    rows_by_id[task_id] = row
            rows = list(rows_by_id.values())
        else:
            rows = read("list", "--all", "--json", "--flat", *flags, "--limit", count)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise BeadsReadError("Beads did not return a valid task list", code="invalid_output")
    selected = []
    for row in rows:
        task_id = row.get("id")
        title = row.get("title")
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise ValueError("Beads returned an invalid task ID")
        if not isinstance(title, str):
            continue
        if offset:
            if not brief:
                _task_projection(row, validate_only=True)
            offset -= 1
            continue
        selected.append({key: row[key] for key in _TASK_FIELDS if key in row} if brief else _task_projection(row))
        if limit and len(selected) >= limit:
            break
    return selected


def create_task(
    project_root: Path,
    workspace_id: str,
    principal: str,
    title: str,
    description: str,
    *,
    idempotency_key: str,
    priority: int = 2,
    issue_type: str = "task",
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Create one native Beads issue with a deterministic ID and safe retry semantics."""
    title = _bounded_text(title, "task title", 200)
    description = _bounded_text(description, "task description", _MAX_TASK_TEXT)
    if not isinstance(principal, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,95}", principal):
        raise ValueError("a valid Beads actor principal is required")
    if not isinstance(idempotency_key, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}", idempotency_key):
        raise ValueError("idempotency_key must contain 8-128 safe characters")
    if type(priority) is not int or not 0 <= priority <= 4:
        raise ValueError("task priority must be an integer from 0 to 4")
    if issue_type not in _TASK_TYPES:
        raise ValueError("unsupported Beads task type")
    key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
    with _writer(project_root, workspace_id, manifest_path) as run:
        # The prefix is read from the selected Beads store, not guessed from
        # MCP Lab's own repository configuration.
        _, workspace = resolve_workspace(workspace_id)
        store = workspace_store_path(workspace_id, workspace)
        task_id = f"{_issue_prefix(store)}-{key_digest[:16]}"
        try:
            existing = _owned_issue(run, task_id)
        except OwnershipError:
            existing = None
        if existing is not None:
            matches = (
                existing.get("title") == title
                and existing.get("description", "") == description
                and existing.get("priority") == priority
                and existing.get("issue_type") == issue_type
            )
            if not matches:
                raise OwnershipError("idempotency key already belongs to a different Beads task")
            return {"created": False, "task": _task_projection(existing, detailed=True)}
        code, out, err = run(
            "--actor", principal, "create", title,
            "--id", task_id, "--type", issue_type, "--priority", str(priority),
            "--description", description, "--json",
        )
        if code:
            # A lost response after a successful native write is safe to retry:
            # the deterministic ID is checked before surfacing the failure.
            try:
                existing = _owned_issue(run, task_id)
            except OwnershipError:
                existing = None
            if existing is not None:
                matches = (
                    existing.get("title") == title
                    and existing.get("description", "") == description
                    and existing.get("priority") == priority
                    and existing.get("issue_type") == issue_type
                )
                if matches:
                    return {"created": False, "task": _task_projection(existing, detailed=True)}
            detail = (err or out)[-1000:]
            raise OwnershipError(f"Beads create failed (exit {code}): {detail}")
        created = _owned_issue(run, task_id)
        if (
            created.get("title") != title
            or created.get("description", "") != description
            or created.get("priority") != priority
            or created.get("issue_type") != issue_type
        ):
            raise RuntimeError("Beads did not confirm the requested task content")
        return {"created": True, "task": _task_projection(created, detailed=True)}


def update_task(
    project_root: Path,
    workspace_id: str,
    task_id: str,
    principal: str,
    *,
    expected_status: str,
    expected_assignee: str,
    status: str | None = None,
    priority: int | None = None,
    title: str | None = None,
    description: str | None = None,
    expected_description_sha256: str | None = None,
    append_notes: str | None = None,
    expected_notes_sha256: str | None = None,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """CAS-update task fields, using native append-notes for progress."""
    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    if not isinstance(principal, str) or not principal:
        raise ValueError("a Beads actor principal is required")
    if expected_status not in _TASK_STATUSES | {"closed"}:
        raise ValueError("expected_status is invalid")
    if not isinstance(expected_assignee, str) or len(expected_assignee) > 96:
        raise ValueError("expected_assignee must be a string (empty when unassigned)")
    if status is not None and status not in _TASK_STATUSES:
        raise ValueError("status must be open, in_progress, blocked or deferred; use dev_complete to close")
    if priority is not None and (type(priority) is not int or not 0 <= priority <= 4):
        raise ValueError("task priority must be an integer from 0 to 4")
    if title is not None:
        title = _bounded_text(title, "task title", _MAX_TASK_TITLE)
    if description is not None:
        description = _bounded_text(description, "task description", _MAX_TASK_TEXT)
    if append_notes is not None:
        append_notes = _bounded_text(append_notes, "task note", 4000)
    for value, digest, label in (
        (description, expected_description_sha256, "description"),
        (append_notes, expected_notes_sha256, "notes"),
    ):
        if digest is not None and (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError(f"expected_{label}_sha256 must be a SHA-256 digest")
        if value is None and digest is not None:
            raise ValueError(f"expected_{label}_sha256 requires a text update")
        if value is not None and digest is None:
            raise ValueError(f"text update requires expected_{label}_sha256; read dev_context first")
    if all(value is None for value in (status, priority, title, description, append_notes)):
        raise ValueError("at least one task field must be updated")
    text_update = description is not None or append_notes is not None
    # Serialize read/compare/native write among MCP Lab operations in this
    # workspace, without globally serializing unrelated projects.
    with _writer(project_root, workspace_id, manifest_path, exclusive=text_update) as run:
        current = _owned_issue(run, task_id)
        current_assignee = current.get("assignee") or ""
        if current.get("status") != expected_status or current_assignee != expected_assignee:
            raise OwnershipError("Beads task changed; refresh it and retry with the current status and assignee")
        current_description = _text_value(current, "description")
        current_notes = _text_value(current, "notes")
        if description is not None and _text_digest(current_description) != expected_description_sha256:
            raise OwnershipError("Beads description changed; refresh the exact task text")
        if append_notes is not None and _text_digest(current_notes) != expected_notes_sha256:
            raise OwnershipError("Beads notes changed; refresh before retrying the append")
        if append_notes is not None and len(current_notes) + len(append_notes) + bool(current_notes) > _MAX_TASK_TEXT:
            raise ValueError("task notes exceed the bounded text limit; archive or consolidate them explicitly")
        if (
            (status is None or current.get("status") == status)
            and (priority is None or current.get("priority") == priority)
            and (title is None or current.get("title") == title)
            and (description is None or current_description == description)
            and append_notes is None
        ):
            return {"changed": False, "task": _task_projection(current, detailed=True)}
        arguments = [
            "--actor", principal, "update", task_id,
            "--if-status", expected_status, "--if-assignee", expected_assignee,
        ]
        if status is not None:
            arguments.extend(["--status", status])
        if priority is not None:
            arguments.extend(["--priority", str(priority)])
        if title is not None:
            arguments.extend(["--title", title])
        if description is not None:
            arguments.extend(["--description", description])
        if append_notes is not None:
            arguments.extend(["--append-notes", append_notes])
        arguments.append("--json")
        code, out, err = run(*arguments)
        if code == 13:
            raise OwnershipError("Beads task ownership or status changed before the update")
        if code:
            raise OwnershipError(f"Beads update failed (exit {code}): {(err or out)[-1000:]}")
        updated = _owned_issue(run, task_id)
        if (
            (status is not None and updated.get("status") != status)
            or (priority is not None and updated.get("priority") != priority)
            or (title is not None and updated.get("title") != title)
            or (description is not None and _text_value(updated, "description") != description)
            or (append_notes is not None and description is None
                and _text_value(updated, "description") != current_description)
            or (append_notes is not None and _text_value(updated, "notes") !=
                (current_notes + "\n" if current_notes else "") + append_notes)
        ):
            raise RuntimeError("Beads did not confirm the requested task update")
        return {"changed": True, "task": _task_projection(updated, detailed=True)}



def close_task(
    project_root: Path,
    workspace_id: str,
    task_id: str,
    principal: str,
    *,
    reason: str,
    expected_status: str,
    expected_assignee: str,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """CAS-close an ordinary (run-less) Beads task with bounded evidence.

    Mirrors update_task's ownership CAS but targets the closed status and
    appends the reason to the task notes as the completion evidence. Tasks
    bound to a workflow run are closed by complete_run instead, which also
    records the verified run receipt.
    """
    if not TASK_ID.fullmatch(task_id):
        raise ValueError("use a valid Beads task ID")
    if not isinstance(principal, str) or not principal:
        raise ValueError("a Beads actor principal is required")
    if expected_status not in _TASK_STATUSES:
        raise ValueError("expected_status is invalid")
    if not isinstance(expected_assignee, str) or len(expected_assignee) > 96:
        raise ValueError("expected_assignee must be a string (empty when unassigned)")
    reason = _bounded_text(reason, "completion reason", 4000)
    with _writer(project_root, workspace_id, manifest_path, exclusive=True) as run:
        from mcp_lab.run_store import find_submission

        if find_submission(workspace_id, f"beads:{task_id}") is not None:
            raise OwnershipError("run-bound tasks require dev_complete after verification and approved review")
        if expected_status == "in_progress" and expected_assignee:
            raise OwnershipError("cannot manually close an assigned claim; inspect dev_context")
        current = _owned_issue(run, task_id)
        current_assignee = current.get("assignee") or ""
        if current.get("status") != expected_status or current_assignee != expected_assignee:
            raise OwnershipError(
                "Beads task changed; refresh it and retry with the current status and assignee"
            )
        if current.get("status") == "closed":
            raise OwnershipError("the task is already closed")
        current_notes = _text_value(current, "notes")
        code, out, err = run(
            "--actor", principal, "update", task_id,
            "--if-status", expected_status, "--if-assignee", expected_assignee,
            "--status", "closed", "--append-notes", reason, "--json",
        )
        if code == 13:
            raise OwnershipError("Beads task ownership or status changed before completion")
        if code:
            raise OwnershipError(f"Beads close failed (exit {code}): {(err or out)[-1000:]}")
        updated = _owned_issue(run, task_id)
        if updated.get("status") != "closed":
            raise RuntimeError("Beads did not confirm the task closure")
        if _text_value(updated, "notes") != (current_notes + "\n" if current_notes else "") + reason:
            raise RuntimeError("Beads did not record the completion evidence")
        return {"changed": True, "task": _task_projection(updated, detailed=True)}

def _dependency_rows(run: Callable[..., Any], task_id: str) -> list[tuple[str, str]]:
    code, out, err = run("dep", "list", task_id, "--json")
    if code:
        raise OwnershipError(f"Beads dependency listing failed (exit {code}): {(err or out)[-1000:]}")
    try:
        rows = json.loads(out)
    except ValueError as exc:
        raise OwnershipError("Beads returned invalid dependency JSON") from exc
    if isinstance(rows, dict):
        if "dependencies" in rows and "items" in rows and rows["dependencies"] != rows["items"]:
            raise OwnershipError("Beads returned conflicting dependency lists")
        rows = rows.get("dependencies", rows.get("items"))
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise OwnershipError("Beads returned an invalid dependency list")
    # bd 1.3.4 lists the linked issues. The add receipt uses explicit
    # edge fields instead. Never infer a blocking edge from missing data.
    normalized = []
    for row in rows:
        issue = (row.get("id"), row.get("dependency_type"))
        edge = (row.get("depends_on_id"), row.get("type"))
        if "issue_id" in row and row["issue_id"] != task_id:
            raise OwnershipError("Beads returned a dependency for a different task")
        if "depends_on_id" in row or "type" in row:
            if ("id" in row or "dependency_type" in row) and issue != edge:
                raise OwnershipError("Beads returned conflicting dependency edge fields")
            issue = edge
        target, kind = issue
        if not isinstance(target, str) or not TASK_ID.fullmatch(target) or not isinstance(kind, str) or not kind:
            raise OwnershipError("Beads returned an ambiguous dependency edge")
        normalized.append((target, kind))
    return normalized


def set_dependency(
    project_root: Path,
    workspace_id: str,
    task_id: str,
    depends_on: str,
    principal: str,
    *,
    operation: str = "add",
    dependency_type: str = "blocks",
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Add/remove one native Beads edge, preserving upstream cycle checks."""
    if not TASK_ID.fullmatch(task_id) or not TASK_ID.fullmatch(depends_on):
        raise ValueError("both task IDs must be valid Beads IDs")
    if task_id == depends_on:
        raise ValueError("a task cannot depend on itself")
    if not isinstance(principal, str) or not principal:
        raise ValueError("a Beads actor principal is required")
    if operation not in {"add", "remove"}:
        raise ValueError("dependency operation must be add or remove")
    if dependency_type not in _DEPENDENCY_TYPES:
        raise ValueError("unsupported Beads dependency type")
    with _writer(project_root, workspace_id, manifest_path) as run:
        _owned_issue(run, task_id)
        _owned_issue(run, depends_on)
        rows = _dependency_rows(run, task_id)
        edge = (depends_on, dependency_type)
        matching = edge in rows
        if operation == "add" and matching:
            return {"changed": False, "task_id": task_id, "depends_on": depends_on, "type": dependency_type}
        if operation == "remove" and not matching:
            return {"changed": False, "task_id": task_id, "depends_on": depends_on, "type": dependency_type}
        if operation == "remove":
            pair = [row for row in rows if row[0] == depends_on]
            if len(pair) != 1:
                raise OwnershipError("dependency removal is ambiguous; inspect the native dependency graph first")
            code, out, err = run("--actor", principal, "dep", "remove", task_id, depends_on)
        else:
            code, out, err = run(
                "--actor", principal, "dep", "add", task_id, depends_on,
                "--type", dependency_type, "--json",
            )
        exists = edge in _dependency_rows(run, task_id)
        if code:
            # A lost response on add is safe when the exact edge now exists.
            if operation == "add" and exists:
                return {"changed": False, "task_id": task_id, "depends_on": depends_on, "type": dependency_type}
            raise OwnershipError(f"Beads dependency {operation} failed (exit {code}): {(err or out)[-1000:]}")
        if exists != (operation == "add"):
            raise RuntimeError("Beads did not confirm the requested dependency change")
        return {"changed": True, "task_id": task_id, "depends_on": depends_on, "type": dependency_type}
