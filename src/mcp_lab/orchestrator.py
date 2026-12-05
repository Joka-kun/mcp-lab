"""Persist and verify local development attempts on a recorded Git base."""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from pathlib import Path
from typing import Any

from mcp_lab._process import ProcessResult, run_bounded_process
from mcp_lab.state import private_state_dir, resolve_workspace

_RUN_ID = re.compile(r"[0-9a-f]{32}")
_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_MAX_PATCH = 2 * 1024 * 1024
_MAX_ATTEMPTS = 3
_SHELLS = {"ash", "bash", "dash", "fish", "ksh", "sh", "tcsh", "zsh"}


def _write(path: Path, content: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _save(directory: Path, run: dict[str, Any]) -> None:
    _write(directory / "run.json", (json.dumps(run, ensure_ascii=False, indent=2) + "\n").encode())


def _directory(run_id: str) -> Path:
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError("invalid run ID")
    runs = private_state_dir() / "runs"
    runs.mkdir(mode=0o700, exist_ok=True)
    directory = runs / run_id
    for path in (runs, directory):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError("invalid local run directory")
        if path.exists():
            info = path.stat()
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise PermissionError("local run directory must be owner-only")
    return directory


def _read(directory: Path) -> dict[str, Any]:
    try:
        return json.loads((directory / "run.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError("unknown local run") from exc


def get_run(run_id: str) -> dict[str, Any]:
    return _read(_directory(run_id))


def _executable(value: str) -> str:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("use an absolute executable path")
    if path.resolve().name in _SHELLS or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("choose a trusted executable rather than a shell")
    return str(path)


def _environment(home: Path) -> dict[str, str]:
    return {
        "PATH": os.defpath,
        "HOME": str(home),
        "TMPDIR": str(home),
        "LC_ALL": "C.UTF-8",
        "GIT_ALLOW_PROTOCOL": "file",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }


def _git(cwd: Path, home: Path, *args: str) -> str:
    executable = shutil.which("git", path=os.defpath)
    if executable is None:
        raise ValueError("Git is required for local development runs")
    result = run_bounded_process(
        [executable, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args],
        cwd=cwd,
        environment=_environment(home),
        timeout_seconds=120,
        max_total_output_bytes=65536,
    )
    if result.returncode:
        raise RuntimeError(f"Git {args[0]} failed: {result.stderr.strip()[:1000]}")
    return result.stdout.removesuffix("\n")


def start_run(workspace_id: str, request: str, check: list[str]) -> dict[str, Any]:
    request = request.strip()
    if not request or len(request) > 16000:
        raise ValueError("request must contain 1–16000 characters")
    if not check or any("\0" in argument for argument in check):
        raise ValueError("a verification executable and optional arguments are required")
    check = [_executable(check[0]), *check[1:]]
    _, root = resolve_workspace(workspace_id)
    home = private_state_dir()
    if home.is_relative_to(root):
        raise ValueError("MCP Lab state for run attempts must be outside the registered worktree")
    git_root = Path(_git(root, home, "rev-parse", "--show-toplevel"))
    if git_root != root:
        raise ValueError("register the Git repository root as the workspace")
    base = _git(root, home, "rev-parse", "HEAD")
    if not _COMMIT.fullmatch(base):
        raise RuntimeError("could not capture the workspace commit")
    run_id = uuid.uuid4().hex
    directory = _directory(run_id)
    directory.mkdir(mode=0o700)
    run = {
        "id": run_id, "workspace_id": workspace_id, "workspace_path": str(root),
        "base_commit": base, "request": request, "check": check,
        "status": "awaiting_candidate", "attempts": [],
    }
    _write(directory / "request.txt", (request + "\n").encode())
    _save(directory, run)
    return run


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


def _launch(argv: list[str], workspace: Path, home: Path, **variables: str) -> ProcessResult:
    return run_bounded_process(
        argv, cwd=workspace, environment=_environment(home) | variables,
        timeout_seconds=180, max_total_output_bytes=_MAX_PATCH,
    )


def resume_run(run_id: str, patch: Path | None, executor: str | None) -> dict[str, Any]:
    directory = _directory(run_id)
    _read(directory)
    descriptor = os.open(
        directory / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600,
    )
    with os.fdopen(descriptor, "rb") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("an attempt is already running") from exc
        run = _read(directory)
        if run["status"] == "verified":
            return run
        attempts = run["attempts"]
        if len(attempts) >= _MAX_ATTEMPTS:
            raise ValueError("attempt limit reached; retained evidence is available through status")
        if patch is not None and executor is not None:
            raise ValueError("choose either a patch or an executor")
        selected_executor = _executable(executor) if executor is not None else None
        candidate = _read_patch(patch) if patch is not None else None
        if candidate is None and selected_executor is None:
            saved = directory / "candidate.patch"
            if not saved.exists():
                raise ValueError("provide --patch or --executor for the first attempt")
            candidate = _read_patch(saved)
        _, root = resolve_workspace(run["workspace_id"])
        if str(root) != run["workspace_path"] or directory.is_relative_to(root):
            raise ValueError("registered workspace path changed after the run started")
        if run["status"] == "running":
            attempts[-1]["status"] = "interrupted"
        attempt_dir = directory / f"attempt-{len(attempts) + 1}"
        attempt_dir.mkdir(mode=0o700, exist_ok=True)
        attempt = {"status": "running", "directory": str(attempt_dir)}
        attempts.append(attempt)
        run["status"] = "running"
        if candidate is not None:
            _write(directory / "candidate.patch", candidate)
        _save(directory, run)
        try:
            _verify(root, directory, attempt_dir, run, attempt, candidate, selected_executor)
        except (OSError, ValueError, RuntimeError) as exc:
            attempt.update(status="failed", error=str(exc))
        run["status"] = attempt["status"]
        _save(directory, run)
        return run


def _verify(
    root: Path, directory: Path, attempt_dir: Path, run: dict[str, Any],
    attempt: dict[str, Any], candidate: bytes | None, executor: str | None,
) -> None:
    home = attempt_dir / "home"
    home.mkdir(mode=0o700)
    checkout = attempt_dir / "checkout"
    # Local clone copies object files without preserving hooks or remote settings.
    _git(attempt_dir, home, "clone", "--local", "--no-hardlinks", "--no-checkout", "--", str(root), str(checkout))
    _git(checkout, home, "remote", "remove", "origin")
    _git(checkout, home, "checkout", "--detach", run["base_commit"])
    if executor is not None:
        generated = _launch([executor], checkout, home, MCP_LAB_REQUEST_FILE=str(directory / "request.txt"))
        _write(attempt_dir / "executor.stderr.txt", generated.stderr.encode())
        if generated.returncode:
            raise RuntimeError(f"local executor exited with status {generated.returncode}")
        candidate = generated.stdout.encode()
        if not candidate or len(candidate) > _MAX_PATCH:
            raise ValueError("executor must emit a non-empty patch of at most 2 MiB")
        if _git(checkout, home, "status", "--porcelain", "--untracked-files=normal"):
            raise ValueError("executor must emit the patch without editing the checkout")
        _write(directory / "candidate.patch", candidate)

    if candidate is None:
        raise ValueError("no local candidate patch")
    patch_path = attempt_dir / "candidate.patch"
    _write(patch_path, candidate)
    _git(checkout, home, "apply", "--index", "--", str(patch_path))
    expected_tree = _git(checkout, home, "write-tree")
    if expected_tree == _git(checkout, home, "rev-parse", "HEAD^{tree}"):
        raise ValueError("candidate does not change the recorded Git tree")
    result = _launch(run["check"], checkout, home)
    _write(attempt_dir / "check.stdout.txt", result.stdout.encode())
    _write(attempt_dir / "check.stderr.txt", result.stderr.encode())
    attempt["check_exit_code"] = result.returncode
    if result.returncode:
        raise RuntimeError(f"verification exited with status {result.returncode}")
    if (
        _git(checkout, home, "write-tree") != expected_tree
        or _git(checkout, home, "diff", "--name-only", "--")
        or _git(checkout, home, "rev-parse", "HEAD") != run["base_commit"]
    ):
        raise ValueError("verification changed the candidate checkout")
    _write(directory / "result.patch", candidate)
    attempt.update(status="verified", verified_tree=expected_tree)
    run["result_patch"] = str(directory / "result.patch")
