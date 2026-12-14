"""Bounded Git project lifecycle operations for registered MCP Lab projects.

This is the Project Manager Git surface. It owns inspection, comparison,
validation and the two-phase merge. Every operation resolves its repository
through the canonical workspace resolver, runs fixed argv through the shared
bounded process runner, and never accepts an arbitrary path or command string.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
import uuid
from contextlib import contextmanager
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from mcp_lab._process import ProcessResult, git_environment, run_bounded_process
from mcp_lab.state import private_state_dir, resolve_workspace

_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,200}$")
_PLAN_ID = re.compile(r"^[0-9a-f]{32}$")
_MAX_HISTORY = 200
_MAX_PATHS = 500
_PLAN_TTL_SECONDS = 1800
_GIT_TIMEOUT = 60
_GIT_OUTPUT = 512 * 1024
_CREDENTIAL = re.compile(r"(//)([^/@]*)@")
_SECRET_QUERY = re.compile(r"([?&](?:token|password|auth|key)=)[^&#]*", re.I)


class ProjectGitError(RuntimeError):
    """A Git project lifecycle operation was refused or failed."""


def _git(
    root: Path, *arguments: str,
    environment: dict[str, str] | None = None,
    timeout: int = _GIT_TIMEOUT,
    output: int = _GIT_OUTPUT,
    input_data: bytes | None = None,
) -> ProcessResult:
    executable = shutil.which("git", path=os.defpath)
    if executable is None:
        raise ProjectGitError("Git is required for project lifecycle operations")
    argv = [
        executable,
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
            timeout_seconds=timeout, max_total_output_bytes=output,
            input=input_data,
        )
    except (OSError, RuntimeError) as exc:
        raise ProjectGitError(f"bounded Git operation failed: {exc}") from exc


def _checked(
    root: Path, *arguments: str,
    environment: dict[str, str] | None = None,
    timeout: int = _GIT_TIMEOUT,
    output: int = _GIT_OUTPUT,
) -> str:
    result = _git(root, *arguments, environment=environment, timeout=timeout, output=output)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[:1000]
        raise ProjectGitError(f"Git {arguments[0]} failed: {detail or 'no diagnostic output'}")
    return result.stdout


def _repository(workspace_id: str) -> tuple[str, Path]:
    """Resolve a registered workspace and re-verify it is the Git top level."""
    try:
        workspace, root = resolve_workspace(workspace_id, allow_name=True)
    except (OSError, ValueError) as exc:
        raise ProjectGitError("unknown or unavailable registered workspace") from exc
    top = Path(_checked(root, "rev-parse", "--show-toplevel").strip())
    if top != root:
        raise ProjectGitError("registered workspace is not the Git repository root")
    return workspace.id, root


def _branch_name(value: str, label: str) -> str:
    if not isinstance(value, str) or not _BRANCH.fullmatch(value):
        raise ProjectGitError(f"{label} must be a valid Git branch name")
    if value.endswith("/") or value.endswith("."):
        raise ProjectGitError(f"{label} must not end with a slash or dot")
    if ".." in value or "//" in value:
        raise ProjectGitError(f"{label} must not contain empty path segments")
    if any(character in value for character in "~^:?*[]\\"):
        raise ProjectGitError(f"{label} contains an unsupported Git ref character")
    return value


def _redact_url(url: str) -> str:
    redacted = _CREDENTIAL.sub(r"\1***@", url)
    return _SECRET_QUERY.sub(r"\1***", redacted)


def _sha(value: str) -> str:
    value = value.strip()
    if not _SHA.fullmatch(value):
        raise ProjectGitError("Git did not return a valid object ID")
    return value


@contextmanager
def _scratch(parent: Path | None = None) -> Iterator[Path]:
    """One disposable Git repository for cross-repository computation."""
    base = parent or private_state_dir()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="git-lifecycle-", dir=base) as temporary:
        root = Path(temporary) / "repo"
        root.mkdir()
        yield root


def _fetch_pair(
    scratch: Path,
    target_root: Path, target_branch: str,
    source_root: Path, source_branch: str,
) -> None:
    target_format = _checked(target_root, "rev-parse", "--show-object-format").strip()
    source_format = _checked(source_root, "rev-parse", "--show-object-format").strip()
    if target_format not in {"sha1", "sha256"} or source_format not in {"sha1", "sha256"}:
        raise ProjectGitError("Git repository has an unknown object format")
    if target_format != source_format:
        raise ProjectGitError("Git repositories use different object formats")
    _checked(scratch, "init", "-q", "-b", "result", f"--object-format={target_format}")
    _checked(scratch, "remote", "add", "target", str(target_root))
    _checked(scratch, "remote", "add", "source", str(source_root))
    target_ref = "HEAD" if target_branch == "HEAD" else f"refs/heads/{target_branch}"
    source_ref = "HEAD" if source_branch == "HEAD" else f"refs/heads/{source_branch}"
    _checked(scratch, "fetch", "-q", "--no-tags", "target",
             f"{target_ref}:refs/remotes/target/{target_branch}")
    _checked(scratch, "fetch", "-q", "--no-tags", "source",
             f"{source_ref}:refs/remotes/source/{source_branch}")


def _head(root: Path, branch: str) -> str:
    return _sha(_checked(root, "rev-parse", f"refs/heads/{branch}"))


def inspect_source(workspace_id: str) -> dict[str, Any]:
    """Return bounded read-only facts about one registered Git project."""
    workspace_id, root = _repository(workspace_id)
    head = _sha(_checked(root, "rev-parse", "HEAD"))
    branch_name = _checked(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    branch = None if branch_name == "HEAD" else branch_name
    status = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    dirty = bool(status.stdout)
    commits = _checked(root, "rev-list", "--count", "HEAD").strip()
    roots = _checked(root, "rev-list", "--max-parents=0", "HEAD").split()
    object_format = _checked(root, "rev-parse", "--show-object-format").strip()
    size = sum(
        path.stat().st_size
        for path in (root / ".git").rglob("*")
        if path.is_file() and not path.is_symlink()
    )
    return {
        "workspace_id": workspace_id,
        "path": str(root),
        "head_sha": head,
        "branch": branch,
        "dirty": dirty,
        "commit_count": int(commits) if commits.isdigit() else None,
        "root_commits": roots,
        "object_format": object_format,
        "repository_bytes": size,
        "remotes": _list_remotes(root),
    }


def list_branches(workspace_id: str) -> dict[str, Any]:
    """Return local and remote branches with upstream tracking information."""
    _, root = _repository(workspace_id)
    format_string = "%(refname)%09%(objectname)%09%(upstream:short)%09%(upstream:track)"
    local = _checked(root, "for-each-ref", "--format", format_string, "refs/heads")
    remote = _checked(root, "for-each-ref", "--format", format_string, "refs/remotes")
    def parse(raw: str) -> list[dict[str, Any]]:
        branches = []
        for line in raw.splitlines():
            if not line.strip():
                continue
            refname, oid, upstream, track = line.split("\t")
            branches.append({
                "ref": refname,
                "name": refname.rsplit("/", 1)[-1],
                "commit": oid,
                "upstream": upstream or None,
                "tracking": track or None,
            })
        return branches
    return {"local": parse(local), "remote": parse(remote)}


def list_history(workspace_id: str, limit: int = 20, path: str | None = None) -> dict[str, Any]:
    """Return a bounded commit history, optionally filtered by one path."""
    if not 1 <= limit <= _MAX_HISTORY:
        raise ProjectGitError(f"limit must be between 1 and {_MAX_HISTORY}")
    _, root = _repository(workspace_id)
    arguments = [
        "log", f"--max-count={limit}",
        "--format=%H%x1f%an%x1f%aI%x1f%s", "--no-merges",
    ]
    if path:
        arguments += ["--", path]
    raw = _checked(root, *arguments)
    commits = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        sha, author, date, subject = line.split("\x1f")
        commits.append({"sha": sha, "author": author, "date": date, "subject": subject})
    return {"commits": commits, "limit": limit, "path": path}


def list_remotes(workspace_id: str) -> dict[str, Any]:
    """Return remote names and credential-redacted URLs."""
    _, root = _repository(workspace_id)
    return {"remotes": _list_remotes(root)}


def _list_remotes(root: Path) -> list[dict[str, str]]:
    raw = _git(root, "remote", "-v").stdout
    remotes: dict[str, dict[str, str]] = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        name, url = parts[0], parts[1]
        direction = parts[2].strip("()") if len(parts) > 2 else "fetch"
        entry = remotes.setdefault(name, {"name": name})
        entry[f"{direction}_url"] = _redact_url(url)
    return list(remotes.values())


def validate_repository(workspace_id: str) -> dict[str, Any]:
    """Check repository sanity and report whether history can be rolled back."""
    workspace_id, root = _repository(workspace_id)
    head = _sha(_checked(root, "rev-parse", "HEAD"))
    refs = _checked(root, "for-each-ref", "--format=%(refname)").splitlines()
    fsck = _git(root, "fsck", "--connectivity-only", "--no-dangling", timeout=120)
    healthy = fsck.returncode == 0
    # reflog exists is silent on success and does not prove a prior commit.
    reflog = _git(root, "rev-parse", "--verify", "--quiet", "HEAD@{1}^{commit}")
    previous = reflog.stdout.strip()
    return {
        "workspace_id": workspace_id,
        "head_sha": head,
        "ref_count": len([ref for ref in refs if ref.strip()]),
        "integrity": "ok" if healthy else "failed",
        "integrity_detail": (fsck.stderr or fsck.stdout).strip()[:1000] if not healthy else None,
        "rollback_available": (
            reflog.returncode == 0 and _SHA.fullmatch(previous) is not None and previous != head
        ),
    }


def compare_repositories(
    target_workspace_id: str, source_workspace_id: str,
    *, target_branch: str = "HEAD", source_branch: str = "HEAD",
) -> dict[str, Any]:
    """Compare two registered repositories and report their relationship."""
    target_id, target_root = _repository(target_workspace_id)
    source_id, source_root = _repository(source_workspace_id)
    target_branch = _branch_name(target_branch, "target branch") if target_branch != "HEAD" else "HEAD"
    source_branch = _branch_name(source_branch, "source branch") if source_branch != "HEAD" else "HEAD"
    with _scratch() as scratch:
        _fetch_pair(scratch, target_root, target_branch, source_root, source_branch)
        target_ref = f"refs/remotes/target/{target_branch}"
        source_ref = f"refs/remotes/source/{source_branch}"
        base = _git(scratch, "merge-base", target_ref, source_ref)
        merge_base = base.stdout.strip() or None
        counts = _git(scratch, "rev-list", "--left-right", "--count", f"{target_ref}...{source_ref}")
        ahead, behind = (0, 0)
        if counts.stdout.strip():
            parts = counts.stdout.split()
            ahead, behind = int(parts[0]), int(parts[1])
        differences = _git(scratch, "diff", "--name-status", target_ref, source_ref)
        files = [line.split("\t") for line in differences.stdout.splitlines() if line.strip()]
        target_tree = _checked(scratch, "rev-parse", f"{target_ref}^{{tree}}").strip()
        source_tree = _checked(scratch, "rev-parse", f"{source_ref}^{{tree}}").strip()
        target_roots = _checked(scratch, "rev-list", "--max-parents=0", target_ref).split()
        source_roots = _checked(scratch, "rev-list", "--max-parents=0", source_ref).split()
    shared_roots = sorted(set(target_roots) & set(source_roots))
    return {
        "target_workspace_id": target_id,
        "source_workspace_id": source_id,
        "merge_base": merge_base,
        "unrelated_histories": merge_base is None,
        "ahead": ahead,
        "behind": behind,
        "identical_trees": target_tree == source_tree,
        "changed_files": [
            {"status": entry[0], "path": entry[-1]} for entry in files if len(entry) >= 2
        ][: _MAX_PATHS],
        "shared_root_commits": shared_roots,
        "duplicate_clone": bool(shared_roots) or target_tree == source_tree,
    }


def _compute_merge(
    scratch: Path,
    *,
    target_branch: str,
    source_branch: str,
    destination: str | None,
    strategy: str,
    source_head: str,
    target_head: str,
) -> dict[str, Any]:
    target_ref = f"refs/remotes/target/{target_branch}"
    source_ref = f"refs/remotes/source/{source_branch}"
    if (_sha(_checked(scratch, "rev-parse", target_ref)) != target_head
            or _sha(_checked(scratch, "rev-parse", source_ref)) != source_head):
        raise ProjectGitError("fetched Git refs changed during merge preparation")
    base = _git(scratch, "merge-base", target_ref, source_ref)
    if base.returncode not in (0, 1) or base.stdout_truncated or base.stderr_truncated:
        raise ProjectGitError("Git merge-base failed or returned incomplete output")
    merge_base = _sha(base.stdout) if base.returncode == 0 else None
    merge_ref = source_ref
    if destination:
        index = scratch / "prefix.index"
        environment = dict(git_environment(private_state_dir()), GIT_INDEX_FILE=str(index))
        _checked(scratch, "read-tree", f"--prefix={destination}/", source_ref, environment=environment)
        tree = _checked(scratch, "write-tree", environment=environment).strip()
        merge_ref = _checked(
            scratch, "commit-tree", tree, "-p", source_head,
            "-m", f"MCP Lab: place {source_branch} under {destination}",
            environment=dict(environment, GIT_AUTHOR_NAME="MCP Lab",
                              GIT_AUTHOR_EMAIL="mcp-lab@localhost",
                              GIT_COMMITTER_NAME="MCP Lab",
                              GIT_COMMITTER_EMAIL="mcp-lab@localhost"),
        ).strip()
    arguments = ["merge-tree", "--write-tree", "--name-only"]
    if merge_base is None:
        arguments.append("--allow-unrelated-histories")
    arguments += [target_ref, merge_ref]
    result = _git(scratch, *arguments)
    if result.returncode not in (0, 1) or result.stdout_truncated or result.stderr_truncated:
        raise ProjectGitError("Git merge-tree failed or returned incomplete output")
    lines = result.stdout.splitlines()
    if not lines or not _SHA.fullmatch(lines[0].strip()):
        raise ProjectGitError("Git merge-tree did not return a result tree")
    tree = lines[0].strip()
    conflicts: list[str] = []
    for line in lines[1:]:
        if not line.strip():
            break
        conflicts.append(line.strip())
    if bool(conflicts) != (result.returncode == 1):
        raise ProjectGitError("Git merge-tree returned inconsistent conflict evidence")
    resolved: list[str] = []
    if conflicts and strategy in {"target", "source"}:
        side = target_ref if strategy == "target" else merge_ref
        index = scratch / "resolve.index"
        environment = dict(git_environment(private_state_dir()), GIT_INDEX_FILE=str(index))
        _checked(scratch, "read-tree", tree, environment=environment)
        for path in conflicts:
            listing = _git(scratch, "ls-tree", side, "--", path)
            if listing.returncode or not listing.stdout.strip():
                # The chosen side does not carry this path (modify/delete):
                # removing it is the resolution that side implies.
                _checked(scratch, "update-index", "--force-remove", "--", path, environment=environment)
                continue
            mode, _kind, blob = listing.stdout.split()[0:3]
            _checked(
                scratch, "update-index", "--add", "--cacheinfo",
                f"{mode},{blob},{path}", environment=environment,
            )
        tree = _checked(scratch, "write-tree", environment=environment).strip()
        resolved = list(conflicts)
        conflicts = []
    changed = _git(scratch, "diff", "--name-only", target_ref, tree)
    if changed.returncode or changed.stdout_truncated or changed.stderr_truncated:
        raise ProjectGitError("Git merge diff failed or returned incomplete output")
    return {
        "tree": tree,
        "merge_base": merge_base,
        "conflicts": conflicts,
        "resolved": resolved,
        "changed_files": [line for line in changed.stdout.splitlines() if line.strip()][:_MAX_PATHS],
    }


def _plan_directory() -> Path:
    directory = private_state_dir() / "git-merges"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def _load_plan(plan_id: str) -> dict[str, Any]:
    if not _PLAN_ID.fullmatch(plan_id):
        raise ProjectGitError("merge plan ID must be a canonical 32-character hexadecimal ID")
    path = _plan_directory() / f"{plan_id}.json"
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ProjectGitError("unknown merge plan") from exc
    except (ValueError, OSError) as exc:
        raise ProjectGitError("merge plan is unreadable") from exc
    if not isinstance(plan, dict):
        raise ProjectGitError("merge plan is malformed")
    return plan


def merge_preview(
    target_workspace_id: str, source_workspace_id: str,
    *, target_branch: str = "HEAD", source_branch: str = "HEAD",
    destination: str | None = None, strategy: str = "refuse",
    branch: str | None = None,
) -> dict[str, Any]:
    """Compute a merge in a disposable scratch repository and persist a plan."""
    if strategy not in {"refuse", "target", "source"}:
        raise ProjectGitError("conflict strategy must be refuse, target or source")
    if destination is not None:
        destination = destination.strip("/")
        if not destination or not re.fullmatch(r"[A-Za-z0-9._/-]+", destination):
            raise ProjectGitError("destination must be a plain relative path")
    target_id, target_root = _repository(target_workspace_id)
    source_id, source_root = _repository(source_workspace_id)
    target_branch = _branch_name(target_branch, "target branch") if target_branch != "HEAD" else "HEAD"
    source_branch = _branch_name(source_branch, "source branch") if source_branch != "HEAD" else "HEAD"
    target_head = _head(target_root, target_branch) if target_branch != "HEAD" else _sha(
        _checked(target_root, "rev-parse", "HEAD")
    )
    source_head = _head(source_root, source_branch) if source_branch != "HEAD" else _sha(
        _checked(source_root, "rev-parse", "HEAD")
    )
    with _scratch() as scratch:
        _fetch_pair(scratch, target_root, target_branch, source_root, source_branch)
        computed = _compute_merge(
            scratch, target_branch=target_branch, source_branch=source_branch,
            destination=destination, strategy=strategy, source_head=source_head,
            target_head=target_head,
        )
    plan_id = uuid.uuid4().hex
    created = time.time()
    plan = {
        "plan_id": plan_id,
        "target_workspace_id": target_id,
        "source_workspace_id": source_id,
        "target_root": str(target_root),
        "source_root": str(source_root),
        "target_branch": target_branch,
        "source_branch": source_branch,
        "target_head": target_head,
        "source_head": source_head,
        "destination": destination,
        "strategy": strategy,
        "branch": branch,
        "result_tree": computed["tree"],
        "merge_base": computed["merge_base"],
        "conflicts": computed["conflicts"],
        "resolved": computed["resolved"],
        "changed_files": computed["changed_files"],
        "status": "previewed",
        "created_at": created,
        "expires_at": created + _PLAN_TTL_SECONDS,
    }
    (_plan_directory() / f"{plan_id}.json").write_text(
        json.dumps(plan, sort_keys=True), encoding="utf-8",
    )
    return {"plan": plan, "plan_id": plan_id}


def merge_apply(plan_id: str, *, confirmed: bool = False) -> dict[str, Any]:
    """Apply a previewed merge as one new branch through the Host Execution Broker."""
    if confirmed is not True:
        raise ProjectGitError("merge apply requires explicit confirmation")
    plan = _load_plan(plan_id)
    if plan.get("status") == "applied":
        return {"plan_id": plan_id, "status": "existing", "receipt": plan.get("receipt")}
    if time.time() > float(plan["expires_at"]):
        raise ProjectGitError("merge plan has expired")
    from mcp_lab.broker import BrokerClient, broker_socket_from_environment

    socket_path = broker_socket_from_environment()
    if socket_path is None:
        raise ProjectGitError("merge apply requires the configured Host Execution Broker")
    request = {
        "operation": "workspace.git.merge",
        "plan_id": plan_id,
        "target_workspace_id": plan["target_workspace_id"],
        "source_workspace_id": plan["source_workspace_id"],
        "target_branch": plan["target_branch"],
        "source_branch": plan["source_branch"],
        "target_head": plan["target_head"],
        "source_head": plan["source_head"],
        "destination": plan["destination"],
        "strategy": plan["strategy"],
        "branch": plan["branch"],
        "result_tree": plan["result_tree"],
        "confirmed": True,
    }
    from mcp_lab.broker import BrokerError

    try:
        receipt = BrokerClient(socket_path, timeout=180.0).call(request)
    except BrokerError as exc:
        raise ProjectGitError(str(exc)) from exc
    if not isinstance(receipt, dict) or receipt.get("status") not in {"created", "existing"}:
        raise ProjectGitError("host broker returned an invalid merge receipt")
    plan["status"] = "applied"
    plan["receipt"] = receipt
    (_plan_directory() / f"{plan_id}.json").write_text(
        json.dumps(plan, sort_keys=True), encoding="utf-8",
    )
    return {"plan_id": plan_id, "status": receipt["status"], "receipt": receipt}


def _workspace_id_for(path: Path) -> str:
    from mcp_lab.state import list_workspaces

    for workspace in list_workspaces():
        if workspace.path == str(path):
            return workspace.id
    raise ProjectGitError("imported workspace is not registered")


def _is_git_root(path: Path) -> bool:
    return (path / ".git").is_dir()


def _root_commit(root: Path) -> str | None:
    result = _git(root, "rev-list", "--max-parents=0", "HEAD")
    shas = result.stdout.split()
    return shas[0] if shas else None


def import_repository(
    name: str, source: str, *, destination: str | None = None,
    branch: str | None = None, confirm: bool = False,
) -> dict[str, Any]:
    """Clone a Git repository into the managed catalog and register it idempotently."""
    from mcp_lab.projects import _catalog_contains, _catalog_root, attach_project
    from mcp_lab.state import _canonical_workspace_path, _validate_name

    if confirm is not True:
        raise ProjectGitError("project import requires explicit confirmation")
    name, _ = _validate_name(name)
    catalog = _catalog_root()
    target = Path(destination) if destination else catalog / name
    if not target.is_absolute():
        target = catalog / target
    if not _catalog_contains(target, catalog):
        raise ProjectGitError("import destination must be inside the project catalog")
    if _is_git_root(target):
        source_path = Path(source)
        target_root = _root_commit(target)
        if source_path.is_dir():
            if target_root and target_root == _root_commit(source_path):
                workspace = attach_project(name, path=target, repository=None, remote=None, catalog_only=True)
                return {"status": "existing", "workspace_id": workspace.id, "path": str(target)}
        elif target_root:
            # A URL source has no local directory to compare; verify the
            # destination's origin remote corresponds to the source URL so a
            # foreign repository is never accepted as "existing".
            try:
                origin = _git(target, "remote", "get-url", "origin").stdout.strip()
            except ProjectGitError:
                origin = ""
            if origin and origin.rstrip("/") == source.rstrip("/"):
                workspace = attach_project(name, path=target, repository=None, remote=None, catalog_only=True)
                return {"status": "existing", "workspace_id": workspace.id, "path": str(target)}
            raise ProjectGitError("import destination already holds a different repository")
        raise ProjectGitError("import destination already holds a different repository")
    if target.exists():
        raise ProjectGitError("import destination exists and is not a Git repository")
    target.parent.mkdir(parents=True, exist_ok=True)
    arguments = ["clone", "--no-single-branch"]
    if branch:
        arguments += ["--branch", _branch_name(branch, "branch")]
    arguments += [source, str(target)]
    _checked(target.parent, *arguments)
    target = _canonical_workspace_path(target)
    imported_root = _root_commit(target)
    source_path = Path(source)
    if source_path.is_dir():
        # A local source is compared by root commit; a URL source has no local
        # directory to compare against, so the clone itself is the evidence.
        if _root_commit(source_path) != imported_root:
            raise ProjectGitError("imported history does not match the source repository")
    attach_project(name, path=target, repository=None, remote=None, catalog_only=True)
    return {
        "status": "imported", "workspace_id": _workspace_id_for(target), "path": str(target),
        "root_commit": imported_root, "source": source,
    }


def move_project(workspace_id: str, destination: str, *, confirm: bool = False) -> dict[str, Any]:
    """Move a registered project to a new catalog path and re-register it."""
    from mcp_lab.projects import _catalog_contains, _catalog_root
    from mcp_lab.state import (
        _canonical_workspace_path, get_workspace, register_workspace, unregister_workspace,
    )

    if confirm is not True:
        raise ProjectGitError("project move requires explicit confirmation")
    workspace = get_workspace(workspace_id)
    if workspace is None:
        raise ProjectGitError("project move requires a registered workspace")
    _, root = _repository(workspace_id)
    catalog = _catalog_root()
    target = Path(destination)
    if not target.is_absolute():
        target = catalog / target
    if not _catalog_contains(target, catalog):
        raise ProjectGitError("move destination must be inside the project catalog")
    if target.exists():
        raise ProjectGitError("move destination already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Move first: if the move fails the files stay at the original path and
    # the registration is untouched, so no rollback is needed.
    try:
        shutil.move(str(root), str(target))
    except (OSError, shutil.Error) as exc:
        raise ProjectGitError(f"project move failed: {exc}") from exc
    target = _canonical_workspace_path(target)
    moved_root = _root_commit(target)
    if moved_root is None:
        # The moved repository has no history; undo the move completely.
        try:
            shutil.move(str(target), str(root))
        except (OSError, shutil.Error) as exc:
            raise ProjectGitError(
                f"moved repository lost its history and the undo failed: {exc}"
            ) from exc
        raise ProjectGitError("moved repository lost its history")
    unregistered = False
    try:
        unregister_workspace(workspace_id, workspace.name)
        unregistered = True
        moved = register_workspace(workspace.name, target)
    except Exception as exc:  # noqa: BLE001
        # Registration failed after the move; put the files back and restore
        # the registration so the workspace is not left broken.
        try:
            shutil.move(str(target), str(root))
            if unregistered:
                register_workspace(workspace.name, root)
        except Exception as rollback_exc:  # noqa: BLE001
            raise ProjectGitError(
                f"project move registration failed and the rollback failed: {exc}; {rollback_exc}"
            ) from exc
        raise ProjectGitError(f"project move registration failed: {exc}") from exc
    return {
        "status": "moved", "workspace_id": moved.id, "path": str(target),
        "root_commit": moved_root,
    }