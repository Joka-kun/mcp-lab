"""Bounded Git project lifecycle operations for registered MCP Lab projects.

This is the Project Manager Git surface. It owns inspection, comparison,
validation and the two-phase merge. Every operation resolves its repository
through the canonical workspace resolver, runs fixed argv through the shared
bounded process runner, and never accepts an arbitrary path or command string.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
import uuid
from contextlib import contextmanager
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mcp_lab._process import ProcessResult, git_environment, run_bounded_process
from mcp_lab.state import (
    _canonical_workspace_path, _database, _workspace_unregister_preview,
    maintenance_lock, private_state_dir, resolve_workspace,
)

_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,200}$")
_PLAN_ID = re.compile(r"^[0-9a-f]{32}$")
_MAX_HISTORY = 200
_MAX_PATHS = 500
_PLAN_TTL_SECONDS = 1800
_GIT_TIMEOUT = 60
_GIT_OUTPUT = 512 * 1024
_REMOTE_CONFIG = r"^(remote\..*\.(url|pushurl)|url\..*\.(insteadof|pushinsteadof))$"
_REMOTE_NAME = re.compile(r"\w[\w./-]{0,255}\Z")
_REMOTE_HOST = r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*|\[[0-9A-Fa-f:.]+\])"
_URI_AUTHORITY = re.compile(rf"({_REMOTE_HOST})(?::[0-9]{{1,5}})?\Z")
_SCP_REMOTE = re.compile(rf"(?:[A-Za-z0-9_.%+~-]+@)?({_REMOTE_HOST}):([^:@].*)\Z")
_URI_SCHEMES = frozenset({"http", "https", "ssh", "git", "file", "ftp", "ftps", "git+ssh", "ssh+git"})
_REDACTED_REMOTE = "[redacted remote URL]"
_MAX_DISPLAY_REMOTES = 64
_MAX_EFFECTIVE_LOOKUPS = 16  # at most eight remotes require Git to expand URLs
_EFFECTIVE_LOOKUP_SECONDS = 3.0


class ProjectGitError(RuntimeError):
    """A Git project lifecycle operation was refused or failed."""


def _git(
    root: Path, *arguments: str,
    environment: dict[str, str] | None = None,
    timeout: int = _GIT_TIMEOUT,
    output: int = _GIT_OUTPUT,
    input_data: bytes | None = None,
    stdout_errors: str = "replace",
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
            input=input_data, stdout_errors=stdout_errors,
        )
    except UnicodeDecodeError as exc:
        raise ProjectGitError("Git returned a non-UTF-8 path") from exc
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


def _valid_remote_host(host: str) -> bool:
    if not host.startswith("["):
        return ".." not in host
    try:
        ipaddress.IPv6Address(host[1:-1])
    except ValueError:
        return False
    return True


def _redact_url(url: str) -> str:
    """Project supported display syntax, not arbitrary credential-bearing paths."""
    if (not url or len(url) > 16_384 or url != url.strip() or not url.isprintable()
            or "\\" in url or "\ufffd" in url):
        return _REDACTED_REMOTE
    endpoint = re.split(r"[?#]", url, maxsplit=1)[0]
    if "://" in endpoint:
        try:
            parts = urlsplit(endpoint)
            scheme, authority = parts.scheme.lower(), parts.netloc
            if scheme not in _URI_SCHEMES or authority.count("@") > 1 or any(c.isspace() for c in endpoint):
                return _REDACTED_REMOTE
            if scheme == "file":
                if not parts.path.startswith("/") or parts.path.startswith("//") or parts.port is not None:
                    return _REDACTED_REMOTE
                if not authority:
                    return f"file://{parts.path}"
            host_port = authority.rsplit("@", 1)[-1]
            match = _URI_AUTHORITY.fullmatch(host_port)
            if match and _valid_remote_host(match[1]) and (parts.port is None or parts.port > 0):
                return f"{scheme}://{host_port}{parts.path}"
        except ValueError:
            pass
        return _REDACTED_REMOTE
    scp = _SCP_REMOTE.fullmatch(endpoint)
    if scp and _valid_remote_host(scp[1]) and "@" not in scp[2]:
        return f"{scp[1]}:{scp[2]}"
    # A colon before any slash is Git's SCP/helper syntax, not a local path.
    if endpoint and not endpoint.startswith("//") and ":" not in endpoint.split("/", 1)[0] and "@" not in endpoint:
        return endpoint
    return _REDACTED_REMOTE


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


def _branch_ref(branch: str) -> str:
    return "HEAD" if branch == "HEAD" else f"refs/heads/{branch}"


def _fetch_pair(
    scratch: Path,
    target_root: Path, target_branch: str,
    source_root: Path, source_branch: str,
) -> None:
    # One local fetch per distinct repository, even for two branches of one project.
    fetches: dict[Path, list[str]] = {}
    for role, root, branch in (("target", target_root, target_branch), ("source", source_root, source_branch)):
        fetches.setdefault(root, []).append(f"{_branch_ref(branch)}:refs/remotes/{role}/{branch}")
    formats = {_checked(root, "rev-parse", "--show-object-format").strip() for root in fetches}
    if formats - {"sha1", "sha256"}:
        raise ProjectGitError("Git repository has an unknown object format")
    if len(formats) != 1:
        raise ProjectGitError("Git repositories use different object formats")
    (object_format,) = formats
    _checked(scratch, "init", "-q", "-b", "result", f"--object-format={object_format}")
    for root, refspecs in fetches.items():
        _checked(scratch, "fetch", "-q", "--no-tags", "--no-write-fetch-head", str(root), *refspecs)


def _revision_pair(scratch: Path, target: str, source: str) -> tuple[str, str]:
    ids = _checked(scratch, "rev-parse", target, source).splitlines()
    if len(ids) != 2:
        raise ProjectGitError("Git did not return both object IDs")
    return _sha(ids[0]), _sha(ids[1])


def _merge_base(scratch: Path, target_ref: str, source_ref: str) -> str | None:
    base = _git(scratch, "merge-base", target_ref, source_ref)
    if base.returncode not in (0, 1) or base.stdout_truncated or base.stderr_truncated:
        raise ProjectGitError("Git merge-base failed or returned incomplete output")
    return _sha(base.stdout) if base.returncode == 0 else None


def inspect_source(workspace_id: str) -> dict[str, Any]:
    """Return bounded read-only facts about one registered Git project."""
    workspace_id, root = _repository(workspace_id)
    facts = _checked(
        root, "rev-parse", "--show-object-format", "HEAD", "--abbrev-ref", "HEAD",
    ).removesuffix("\n").split("\n")
    if len(facts) != 3:
        raise ProjectGitError("Git did not return repository metadata")
    object_format, revision, branch_name = facts
    head = _sha(revision)
    branch = None if branch_name == "HEAD" else branch_name
    status = _checked(root, "--no-optional-locks", "status", "--porcelain=v1", "-z", "--untracked-files=normal")
    dirty = bool(status)
    commits = _checked(root, "rev-list", "--count", head).strip()
    roots = _checked(root, "rev-list", "--max-parents=0", head).split()
    size = 0
    for path in (root / ".git").rglob("*"):
        try:
            metadata = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(metadata.st_mode):
            size += metadata.st_size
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
                "name": refname.split("/", 2)[2],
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
    # remote -v is a line-oriented presentation. A config value can itself
    # contain tabs/newlines, so parsing it can turn URL data into a remote name.
    snapshot = _git(root, "config", "--null", "--includes", "--get-regexp", _REMOTE_CONFIG, timeout=5)
    if snapshot.returncode == 1 and not snapshot.stdout and not snapshot.stderr:
        return []
    if snapshot.returncode or snapshot.stdout_truncated or not snapshot.stdout.endswith("\0"):
        raise ProjectGitError("could not read Git remotes for display")
    remotes: dict[str, tuple[list[str], list[str]]] = {}
    rewrite_prefixes: list[str] = []
    for record in snapshot.stdout[:-1].split("\0"):
        key, separator, value = record.partition("\n")
        # A selected key that cannot be parsed unambiguously must not opt in
        # to the no-rewrite fast path. Never expose a rewrite base or value.
        if not key.startswith("remote."):
            known = key.startswith("url.") and key.endswith((".insteadof", ".pushinsteadof")) and separator
            rewrite_prefixes.append(value if known else "")
            continue
        name, _, field = key.removeprefix("remote.").rpartition(".")
        if not separator or field not in {"url", "pushurl"} or not _REMOTE_NAME.fullmatch(name):
            continue
        fetch, push = remotes.setdefault(name, ([], []))
        (fetch if field == "url" else push).append(value)

    deadline = time.monotonic() + _EFFECTIVE_LOOKUP_SECONDS
    probes = 0

    def effective(name: str, *flags: str) -> str:
        nonlocal probes
        remaining = deadline - time.monotonic()
        if probes >= _MAX_EFFECTIVE_LOOKUPS or remaining <= 0:
            return _REDACTED_REMOTE
        probes += 1
        try:
            result = _git(root, "remote", "get-url", *flags, "--", name, timeout=min(remaining, 1))
        except ProjectGitError:
            return _REDACTED_REMOTE
        if result.returncode or result.stdout_truncated or not result.stdout.endswith("\n"):
            return _REDACTED_REMOTE
        # Exactly one effective URL per direction, including Git's native
        # insteadOf/pushInsteadOf expansion. Embedded newlines fail closed.
        return _redact_url(result.stdout[:-1])

    prefixes = tuple(rewrite_prefixes)
    output = []
    for name in sorted(remotes)[:_MAX_DISPLAY_REMOTES]:
        fetch, push = remotes[name]
        # Only prove that no rewrite can match. Let Git resolve every
        # possible match rather than duplicating priority or reset rules.
        if (len(fetch) == 1 and fetch[0] and len(push) <= 1 and all(push)
                and not any(url.startswith(prefixes) for url in (*fetch, *push))):
            fetch_url, push_url = _redact_url(fetch[0]), _redact_url((push or fetch)[0])
        else:
            fetch_url, push_url = effective(name), effective(name, "--push")
        output.append({"name": name, "fetch_url": fetch_url, "push_url": push_url})
    return output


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
        merge_base = _merge_base(scratch, target_ref, source_ref)
        counts = _checked(scratch, "rev-list", "--left-right", "--count", f"{target_ref}...{source_ref}").split()
        if len(counts) != 2 or not all(count.isdecimal() for count in counts):
            raise ProjectGitError("Git did not return both revision counts")
        ahead, behind = map(int, counts)
        differences = _checked(scratch, "diff", "--name-status", target_ref, source_ref)
        files = [line.split("\t") for line in differences.splitlines() if line.strip()]
        target_tree, source_tree = _revision_pair(scratch, f"{target_ref}^{{tree}}", f"{source_ref}^{{tree}}")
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
    if _revision_pair(scratch, target_ref, source_ref) != (target_head, source_head):
        raise ProjectGitError("fetched Git refs changed during merge preparation")
    merge_base = _merge_base(scratch, target_ref, source_ref)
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
    arguments = ["merge-tree", "--write-tree", "--name-only", "--no-messages", "-z"]
    if merge_base is None:
        arguments.append("--allow-unrelated-histories")
    arguments += [target_ref, merge_ref]
    result = _git(scratch, *arguments, stdout_errors="strict")
    if result.returncode not in (0, 1) or result.stdout_truncated or result.stderr_truncated:
        raise ProjectGitError("Git merge-tree failed or returned incomplete output")
    tree, _, paths = result.stdout.partition("\0")
    if not result.stdout.endswith("\0") or not _SHA.fullmatch(tree):
        raise ProjectGitError("Git merge-tree did not return a result tree")
    conflicts = [path for path in paths.split("\0") if path]
    if bool(conflicts) != (result.returncode == 1):
        raise ProjectGitError("Git merge-tree returned inconsistent conflict evidence")
    resolved: list[str] = []
    if conflicts and strategy in {"target", "source"}:
        side = target_ref if strategy == "target" else merge_ref
        index = scratch / "resolve.index"
        environment = dict(git_environment(private_state_dir()), GIT_INDEX_FILE=str(index))
        _checked(scratch, "read-tree", tree, environment=environment)
        # Feed Git's exact NUL-delimited paths back as literals. Restore only
        # the scratch index, including deletions on the selected side.
        restored = _git(
            scratch, "--literal-pathspecs", "restore", "--staged", f"--source={side}",
            "--pathspec-from-file=-", "--pathspec-file-nul",
            environment=environment, input_data=paths.encode("utf-8"),
        )
        if restored.returncode:
            raise ProjectGitError("Git could not resolve the conflicted paths")
        tree = _checked(scratch, "write-tree", environment=environment).strip()
        resolved = list(conflicts)
        conflicts = []
    changed = _git(scratch, "diff", "--name-only", "-z", target_ref, tree, stdout_errors="strict")
    if changed.returncode or changed.stdout_truncated or changed.stderr_truncated:
        raise ProjectGitError("Git merge diff failed or returned incomplete output")
    return {
        "tree": tree,
        "merge_base": merge_base,
        "conflicts": conflicts,
        "resolved": resolved,
        "changed_files": [path for path in changed.stdout.split("\0") if path][:_MAX_PATHS],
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
    target_head = _sha(_checked(target_root, "rev-parse", _branch_ref(target_branch)))
    source_head = _sha(_checked(source_root, "rev-parse", _branch_ref(source_branch)))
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
        receipt = plan.get("receipt")
        if not isinstance(receipt, dict) or receipt.get("plan_id") != plan_id:
            raise ProjectGitError("invalid saved merge receipt")
        _, root = _repository(plan["target_workspace_id"])
        branch = _branch_name(receipt.get("branch"), "result branch")
        current = _git(root, "show-ref", "--verify", "--hash", f"refs/heads/{branch}")
        if current.returncode or _sha(current.stdout) != receipt.get("commit_sha"):
            raise ProjectGitError("merge result branch is missing or has changed; no branch was written")
        return {"plan_id": plan_id, "status": "existing", "receipt": receipt}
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


def _root_commit(root: Path) -> str | None:
    result = _git(root, "rev-list", "--max-parents=0", "HEAD")
    shas = result.stdout.split()
    return shas[0] if shas else None


def import_repository(
    name: str, source: str, *, destination: str | None = None,
    branch: str | None = None, confirm: bool = False,
) -> dict[str, Any]:
    """Clone a Git repository into the managed catalog and register it idempotently."""
    from mcp_lab.projects import _catalog_contains, _catalog_root, _is_catalog_git_root, attach_project
    from mcp_lab.state import _validate_name

    if confirm is not True:
        raise ProjectGitError("project import requires explicit confirmation")
    name, _ = _validate_name(name)
    catalog = _catalog_root()
    target = Path(destination) if destination else catalog / name
    if not target.is_absolute():
        target = catalog / target
    if not _catalog_contains(target, catalog):
        raise ProjectGitError("import destination must be inside the project catalog")
    source_path = Path(source)
    if _is_catalog_git_root(target):
        target_root = _root_commit(target)
        if source_path.is_dir():
            matches = target_root == _root_commit(source_path)
        else:
            # A URL source must match the existing clone's origin.
            origin = _git(target, "remote", "get-url", "origin")
            url = origin.stdout.strip()
            matches = origin.returncode == 0 and bool(url) and url.rstrip("/") == source.rstrip("/")
        if not target_root or not matches:
            raise ProjectGitError("import destination already holds a different repository")
        result = {"status": "existing"}
    else:
        if target.exists():
            raise ProjectGitError("import destination exists and is not a Git repository")
        target.parent.mkdir(parents=True, exist_ok=True)
        arguments = ["clone", "--no-single-branch"]
        if branch:
            arguments += ["--branch", _branch_name(branch, "branch")]
        _checked(target.parent, *arguments, "--", source, str(target))
        target = _canonical_workspace_path(target)
        imported_root = _root_commit(target)
        if source_path.is_dir() and _root_commit(source_path) != imported_root:
            raise ProjectGitError("imported history does not match the source repository")
        result = {"status": "imported", "root_commit": imported_root, "source": source}
    project = attach_project(name, path=target, repository=None, remote=None, catalog_only=True)
    return {**result, "workspace_id": project.workspace_id, "path": str(target)}


def _relocation_target(db: sqlite3.Connection, workspace_id: str, destination: str):
    from mcp_lab.projects import _catalog_contains, _catalog_root

    row = db.execute(
        """SELECT w.*, p.id AS project_id, p.repository, p.remote, b.git_anchor
           FROM workspaces w LEFT JOIN projects p ON p.workspace_id=w.id
           LEFT JOIN workspace_bindings b ON b.workspace_id=w.id WHERE w.id=?""",
        (workspace_id,),
    ).fetchone()
    if row is None:
        raise ValueError("a registered workspace ID is required")
    preview = _workspace_unregister_preview(db, row)
    if preview.queued_workflows or preview.running_workflows or preview.awaiting_candidate_workflows:
        raise ValueError("workspace has active workflows")
    catalog = _catalog_root()
    target = catalog / destination
    if not _catalog_contains(target, catalog) or target.resolve(strict=False) != target:
        raise ValueError("destination must be a canonical path in the project catalog")
    if target.parent != catalog and os.path.lexists(target.parent / ".git"):
        raise ValueError("destination cannot be nested inside a Git project")
    if db.execute("SELECT 1 FROM workspaces WHERE root_path=?", (str(target),)).fetchone():
        raise ValueError("destination already registered")
    if private_state_dir().is_relative_to(target) or target.is_relative_to(private_state_dir()):
        raise ValueError("destination overlaps private state")
    return row, target


def _update_binding(db: sqlite3.Connection, row: sqlite3.Row, target: Path, head: str) -> None:
    updated = db.execute(
        "UPDATE workspaces SET root_path=? WHERE id=? AND root_path=?",
        (str(target), row["id"], row["root_path"]),
    )
    if updated.rowcount != 1:
        raise ValueError("workspace registration changed")
    db.execute(
        """INSERT INTO workspace_bindings (workspace_id, git_anchor) VALUES (?, ?)
           ON CONFLICT(workspace_id) DO UPDATE SET git_anchor=excluded.git_anchor""",
        (row["id"], head),
    )
    db.commit()


def _identity_evidence(db: sqlite3.Connection, row: sqlite3.Row, target: Path) -> tuple[str, str | None, str]:
    from mcp_lab.projects import _validate_remote

    workspace_id = row["id"]
    opts = ("-c", f"safe.directory={target}", "--no-replace-objects")
    head = _sha(_checked(target, *opts, "rev-parse", "--verify", "HEAD^{commit}"))
    evidence = "unverified"
    if row["remote"]:
        _validate_remote(target, row["repository"], row["remote"])
        evidence = "remote"
    anchor = row["git_anchor"]
    if not anchor:
        prior = db.execute(
            """SELECT json_extract(payload,'$.base_commit') AS base FROM workflow_runs
               WHERE json_valid(payload) AND json_extract(payload,'$.workspace_id')=?
                 AND json_type(payload,'$.base_commit')='text' ORDER BY rowid DESC LIMIT 1""",
            (workspace_id,),
        ).fetchone()
        anchor = prior["base"] if prior else None
    if anchor:
        if not _SHA.fullmatch(anchor) or _git(target, *opts, "merge-base", "--is-ancestor", anchor, head).returncode:
            raise ValueError("candidate Git history does not contain the recorded commit")
        evidence = "commit+remote" if row["remote"] else "commit"
    return head, anchor, evidence


def move_project(workspace_id: str, destination: str, *, confirm: bool = False) -> dict[str, Any]:
    """Move by rename while keeping the workspace row and linked project."""
    if confirm is not True:
        raise ProjectGitError("project move requires explicit confirmation")
    try:
        with maintenance_lock(exclusive=True), _database() as db:
            db.execute("BEGIN IMMEDIATE")
            row, target = _relocation_target(db, workspace_id, destination)
            _, root = _repository(workspace_id)
            if target.is_relative_to(root) or os.path.lexists(target):
                raise ValueError("move destination exists or is within the source")
            if private_state_dir().is_relative_to(root):
                raise ValueError("cannot move a workspace containing active state")
            from mcp_lab.projects import _is_catalog_git_root

            if not _is_catalog_git_root(root) or os.path.lexists(root / ".git" / "worktrees"):
                raise ValueError("linked Git worktrees cannot be moved safely")
            if db.execute(
                "SELECT 1 FROM workspaces WHERE instr(root_path, ?) = 1 LIMIT 1", (str(root) + "/",),
            ).fetchone():
                raise ValueError("move would detach a nested registered workspace")
            head, _, _ = _identity_evidence(db, row, root)
            target.parent.mkdir(exist_ok=True)
            if _canonical_workspace_path(target.parent) != target.parent:
                raise ValueError("move destination changed")
            # Refuse cross-device copy/delete. A single rename can be undone.
            root.rename(target)
            try:
                if _canonical_workspace_path(target) != target or _sha(_checked(target, "rev-parse", "HEAD")) != head:
                    raise ValueError("moved repository changed identity")
                moved_root = _root_commit(target)
                if moved_root is None:
                    raise ValueError("moved repository lost its history")
                _update_binding(db, row, target, head)
            except Exception:
                if os.path.lexists(root):
                    raise ProjectGitError("original path occupied during rollback; inspect both paths")
                target.rename(root)
                raise
    except (ValueError, OSError, sqlite3.Error) as exc:
        raise ProjectGitError(f"project move failed: {exc}") from exc
    return {"status": "moved", "workspace_id": workspace_id, "path": str(target), "root_commit": moved_root}


def _repair_plan(db: sqlite3.Connection, workspace_id: str, destination: str):
    from mcp_lab.projects import _is_catalog_git_root, _verify_git_root

    row, target = _relocation_target(db, workspace_id, destination)
    try:
        Path(row["root_path"]).lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError("registered path still exists; use project move or retain the original separately")
    if _canonical_workspace_path(target) != target or not _is_catalog_git_root(target):
        raise ValueError("repair requires an ordinary catalog Git root")
    _verify_git_root(target, trust_catalog_path=True)
    head, anchor, evidence = _identity_evidence(db, row, target)
    info = target.lstat()
    plan = {
        "workspace_id": workspace_id, "name": row["name"], "project_id": row["project_id"],
        "previous_path": row["root_path"], "path": str(target), "head": head,
        "recorded_commit": anchor, "repository": row["repository"], "evidence": evidence,
    }
    from mcp_lab import spec_storage, workspace_metadata

    specs = spec_storage.select(workspace_id, target)
    plan["specs"] = "local" if specs == target else ("external" if specs else "missing")
    if specs and specs != target:
        plan["spec_revision"] = spec_storage.verify_history(specs, private_state_dir())
    beads = workspace_metadata._beads(target, workspace_id)
    if beads["status"] not in ("ready", "missing", "read_only"):
        raise ValueError("unsafe or conflicting Beads metadata")
    plan["beads"] = "missing" if beads["status"] == "missing" else beads["location"]
    signature = json.dumps([plan, info.st_dev, info.st_ino, row["remote"]], sort_keys=True)
    plan["preview_sha256"] = hashlib.sha256(signature.encode()).hexdigest()
    return row, target, plan


def repair_preview(workspace_id: str, destination: str) -> dict[str, Any]:
    """Show the exact binding, evidence and digest without changing a path."""
    with _database() as db:
        db.execute("BEGIN")
        return _repair_plan(db, workspace_id, destination)[2]


def repair_workspace(
    workspace_id: str, destination: str, preview_sha256: str, *,
    confirm: bool = False, allow_unverified: bool = False,
) -> dict[str, Any]:
    """Reconnect a missing path without mutating either checkout."""
    if confirm is not True:
        raise ValueError("workspace repair requires explicit confirmation")
    with maintenance_lock(exclusive=True), _database() as db:
        db.execute("BEGIN IMMEDIATE")
        row, target, plan = _repair_plan(db, workspace_id, destination)
        if preview_sha256 != plan["preview_sha256"]:
            raise ValueError("stale repair preview; preview the current binding again")
        if plan["evidence"] == "unverified" and allow_unverified is not True:
            raise ValueError("unverified local repository requires separate operator consent")
        _update_binding(db, row, target, plan["head"])
        return {**plan, "status": "repaired"}
