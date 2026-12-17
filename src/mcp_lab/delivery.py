"""Publish approved workflow trees to GitHub or a confirmed local Git branch."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import time
from bisect import bisect_left
from pathlib import Path
from typing import Any

from mcp_lab.github import _github, _github_environment, repository_name
from mcp_lab._process import git_environment, run_bounded_process
from mcp_lab.workspace_files import _safe_relative_path
from mcp_lab.git import run_git as _git
from mcp_lab.orchestrator import _locked_run, _read_patch, _save, _snapshot, _workflow_scratch, _write

def _remote_heads(checkout: Path, home: Path, environment: dict[str, str], url: str, base: str, branch: str) -> dict[str, str]:
    output = _git(
        checkout, home, "ls-remote", "--refs", url, f"refs/heads/{base}", f"refs/heads/{branch}",
        environment=environment,
    )
    heads: dict[str, str] = {}
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) != 2:
            raise ValueError(f"git ls-remote returned an unexpected line: {line[:128]!r}")
        heads[parts[1]] = parts[0]
    return heads


def _matching_pr(rows: Any, repository: str, base: str, branch: str, commit: str) -> dict[str, Any] | None:
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("unexpected GitHub pull request list")
    for row in rows:
        head = row.get("head") or {}
        if head.get("ref") == branch and (head.get("repo") or {}).get("full_name", "").lower() == repository:
            target = row.get("base") or {}
            if target.get("ref") != base or (target.get("repo") or {}).get("full_name", "").lower() != repository:
                raise ValueError("existing pull request targets a different base")
            if head.get("sha") != commit:
                raise ValueError("existing pull request points at a different commit")
            return row
    return None


def _github_cli() -> str:
    gh = shutil.which("gh")
    if gh is None:
        raise ValueError("GitHub delivery requires the gh CLI")
    return str(Path(gh).resolve())


def _find_pr(gh: str, home: Path, environment: dict[str, str], delivery: dict[str, Any]) -> dict[str, Any] | None:
    repository, base, branch, commit = (delivery[key] for key in ("repository", "base", "branch", "commit"))
    owner = repository.split("/")[0]
    rows = _github(
        gh, home, environment, "--method", "GET", f"repos/{repository}/pulls",
        "-f", f"head={owner}:{branch}", "-f", f"base={base}", "-f", "state=all",
    )
    return _matching_pr(rows, repository, base, branch, commit)


def _record_pr(directory: Path, run: dict[str, Any], pr: dict[str, Any]) -> None:
    delivery = run["delivery"]
    repository = re.escape(delivery["repository"])
    url = pr.get("html_url")
    if not isinstance(url, str) or not re.fullmatch(
        rf"https://github\.com/{repository}/pull/[1-9][0-9]*", url, re.IGNORECASE,
    ):
        raise ValueError("unexpected GitHub pull request URL")
    delivery["pull_request"] = {"url": url, "number": pr.get("number"), "draft": pr.get("draft")}
    _save(directory, run)


def pull_request_url(delivery: dict[str, Any]) -> str | None:
    """Return the recorded pull request URL from either receipt format."""
    pull_request = delivery.get("pull_request")
    if isinstance(pull_request, str):
        return pull_request
    if isinstance(pull_request, dict):
        url = pull_request.get("url")
        return url if isinstance(url, str) else None
    return None


def reconcile_run(run_id: str) -> dict[str, Any]:
    """Recover a delivery receipt using GitHub reads and the persisted intent."""
    with _locked_run(run_id) as (directory, run):
        delivery = run.get("delivery")
        if not delivery:
            raise ValueError("no recorded publication intent")
        if delivery.get("pull_request"):
            return run
        gh = _github_cli()
        with _workflow_scratch(directory) as temporary:
            existing = _find_pr(gh, temporary, _github_environment(gh), delivery)
        if existing is not None:
            _record_pr(directory, run, existing)
        return run


def _parse_name_status_z(raw: str) -> list[dict[str, str]]:
    """Parse Git's NUL-delimited --name-status output without path quoting ambiguity."""
    if not raw:
        return []
    if not raw.endswith("\0"):
        raise ValueError("Git returned an incomplete file-change list")
    fields = raw[:-1].split("\0")
    result: list[dict[str, str]] = []
    index = 0
    while index < len(fields):
        status = fields[index]
        index += 1
        if not re.fullmatch(r"(?:[MADT]|R[0-9]{1,3}|C[0-9]{1,3})", status):
            raise ValueError("candidate tree contains an unsupported Git change status")
        if status[0] in {"R", "C"}:
            if index + 1 >= len(fields) or not fields[index] or not fields[index + 1]:
                raise ValueError("Git returned an incomplete rename/copy record")
            old_path, path = fields[index], fields[index + 1]
            index += 2
            _safe_relative_path(old_path)
            _safe_relative_path(path)
            result.append({"status": status, "old_path": old_path, "path": path})
        else:
            if index >= len(fields) or not fields[index]:
                raise ValueError("Git returned an incomplete file-change record")
            path = fields[index]
            index += 1
            _safe_relative_path(path)
            result.append({"status": status, "path": path})
        if len(result) > 500:
            raise ValueError("candidate file list exceeds the 500-file preview limit")
    return result


def _raw_changes(raw: str, width: int) -> dict[str, str]:
    """Keep both file modes and full old/new object IDs. Renames are delete + add."""
    if not raw:
        return {}
    fields = raw.split("\0")
    if fields.pop() or len(fields) % 2:
        raise ValueError("incomplete Git change evidence")
    oid = rf"[0-9a-f]{{{width}}}"
    record = re.compile(rf":[0-7]{{6}} [0-7]{{6}} {oid} {oid} [ADMT]")
    changes = {}
    for metadata, path in zip(fields[::2], fields[1::2]):
        if not record.fullmatch(metadata) or not path or path in changes:
            raise ValueError("invalid Git change evidence")
        changes[path] = metadata
    return changes


def _compare_rebase_paths(root: Path, home: Path, base: str, head: str, checkout: Path) -> str:
    """Compare a caller-reconstructed disposable index against a pinned successor of base."""
    from mcp_lab.workspace_files import _SHA, _git as inspect_git

    if (not all(isinstance(oid, str) and _SHA.fullmatch(oid) for oid in (base, head))
            or len(base) != len(head) or base == head):
        raise ValueError("expected distinct full commit IDs of the same format")
    flags = ("--no-replace-objects", "diff", "--raw", "--no-abbrev", "--no-renames",
             "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "-z")
    try:
        inspect_git(root, "--no-replace-objects", "merge-base", "--is-ancestor", base, head)
        candidate = _raw_changes(_git(checkout, home, *flags, "--cached", base, "--",
                                      exact_text=True, max_output_bytes=256 * 1024), len(base))
        if not 1 <= len(candidate) <= 500:
            raise ValueError("expected 1–500 candidate paths")
        for path, metadata in candidate.items():
            _safe_relative_path(path)
            if not re.match(r":(?:000000|100644|100755) (?:000000|100644|100755) ", metadata):
                raise ValueError("only regular candidate files can be replayed")
        upstream = _raw_changes(inspect_git(root, *flags, base, head, "--",
                                             max_output=1024 * 1024), len(head))
        if inspect_git(root, "rev-parse", "HEAD").strip() != head:
            raise ValueError("workspace HEAD moved")
    except (OSError, ValueError, RuntimeError) as exc:
        raise ValueError("cannot prove candidate changes against this workspace HEAD") from exc

    # A new file at a parent or below a proposed path also blocks replay.
    ordered = sorted(upstream)
    for path in candidate:
        index = bisect_left(ordered, path + "/")
        if (index < len(ordered) and ordered[index].startswith(path + "/")) or any(
            str(parent) in upstream for parent in Path(path).parents
        ):
            return "overlapping_changes"
    if all(upstream.get(path) == metadata for path, metadata in candidate.items()):
        return "content_present"
    return "unchanged_paths" if candidate.keys().isdisjoint(upstream) else "overlapping_changes"


def _head_preflight(run: dict[str, Any], checkout: Path, home: Path) -> dict[str, str]:
    """Advisory only. Never transfer an approval or infer merge/deployment."""
    from mcp_lab.workspace_files import _workspace

    if not run.get("workspace_path"):
        return {"status": "unknown"}
    try:
        _, root, head, _ = _workspace(run["workspace_id"])
        if str(root) != run.get("workspace_path"):
            return {"status": "unknown"}
        base = run["base_commit"]
        status = "current" if head == base else _compare_rebase_paths(root, home, base, head, checkout)
        return {"head_sha": head, "status": status}
    except (OSError, RuntimeError, ValueError):
        return {"status": "unknown"}


def _git_large(
    checkout: Path, home: Path, *arguments: str, max_output_bytes: int,
    input: str | None = None,
) -> str:
    executable = shutil.which("git", path=os.defpath)
    if executable is None:
        raise ValueError("Git is required for candidate export")
    result = run_bounded_process(
        [
            executable, "-c", "core.hooksPath=/dev/null",
            "-c", "core.fsmonitor=false", *arguments,
        ],
        cwd=checkout,
        environment=git_environment(home),
        timeout_seconds=30,
        max_total_output_bytes=max_output_bytes,
        input=input.encode("utf-8") if input is not None else None,
        stdout_errors="strict",
    )
    if result.returncode:
        raise ValueError(f"Git {arguments[0]} failed during candidate export: {result.stderr.strip()[:1000]}")
    if result.stdout_truncated or result.stderr_truncated:
        raise ValueError("Git returned incomplete candidate export output")
    return result.stdout


_EXPORT_AGGREGATE_LIMIT = 2 * 1024 * 1024
_EXPORT_FILE_LIMIT = 256 * 1024


def _parse_cat_file_batch(batch: str, blob_shas: list[str]) -> dict[str, str]:
    """Parse one `git cat-file --batch` reply into per-blob content.

    The reply repeats `<sha> <type> <size>\\n<size bytes>\\n` per requested
    blob. Cumulative sizes are bounded here so a pathological candidate
    cannot make the batch exceed the export aggregate limit by much.
    """
    raw = batch.encode("utf-8")
    result: dict[str, str] = {}
    position = 0
    cumulative = 0
    for sha in blob_shas:
        header_end = raw.find(b"\n", position)
        if header_end < 0:
            raise ValueError("Git cat-file --batch output is truncated")
        header = raw[position:header_end]
        position = header_end + 1
        parts = header.split(b" ")
        if len(parts) != 3 or parts[0] != sha.encode("ascii") or parts[1] != b"blob":
            raise ValueError("Git cat-file --batch returned an unexpected record")
        if not parts[2] or not re.fullmatch(rb"[0-9]+", parts[2]):
            raise ValueError("Git cat-file --batch returned an invalid blob size")
        size = int(parts[2])
        if size > _EXPORT_FILE_LIMIT:
            raise ValueError(f"candidate file exceeds the 256 KiB export limit: {sha}")
        cumulative += size
        if cumulative > _EXPORT_AGGREGATE_LIMIT + 64 * 1024:
            raise ValueError("candidate export exceeds the 2 MiB aggregate limit")
        payload_end = position + size
        if payload_end >= len(raw) or raw[payload_end:payload_end + 1] != b"\n":
            raise ValueError("Git cat-file --batch output is truncated or malformed")
        try:
            content = raw[position:payload_end].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Git cat-file --batch returned invalid UTF-8 content") from exc
        result[sha] = content
        position = payload_end + 1
    if position != len(raw):
        raise ValueError("Git cat-file --batch output contains trailing data")
    return result


def preview_run(
    run_id: str, *, page_offset: int | None = None,
    expected_payload_sha256: str | None = None,
) -> dict[str, Any]:
    """Return a summary or a bounded page of the approved candidate patch."""
    _validate_export_page(page_offset, expected_payload_sha256)
    with _locked_run(run_id) as (directory, run):
        if run.get("status") != "verified":
            raise ValueError("the workflow must pass verification before preview")
        if page_offset is not None:
            review = run.get("review") or {}
            latest_tree = (run.get("attempts") or [{}])[-1].get("verified_tree")
            if (
                review.get("decision") != "approved"
                or not isinstance(latest_tree, str)
                or review.get("verified_tree") != latest_tree
            ):
                raise ValueError("paged preview requires an approved review of the latest verified tree")
        with _workflow_scratch(directory) as stage:
            checkout, home, patch, tree = _snapshot(directory, stage, run)
            if page_offset is not None:
                if tree != latest_tree:
                    raise ValueError("preview candidate does not match the approved tree")
                return _payload_page(
                    _read_patch(patch), page_offset, expected_payload_sha256,
                    format_name="patch-base64-v1", label="preview",
                    identity={
                        "run_id": run_id, "verified_tree": tree,
                        "base_commit": run["base_commit"],
                    },
                )
            names = _git(checkout, home, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--name-status", "-z", "--", exact_text=True)
            diff_stat = _git(checkout, home, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--stat", "--")
            try:
                raw_diff = _git(
                    checkout, home, "diff", "--cached", "--no-color",
                    "--no-ext-diff", "--no-textconv", "--unified=3", "--", exact_text=True,
                )
                diff_preview = raw_diff[:32 * 1024]
                diff_truncated = len(raw_diff) > 32 * 1024
            except (ValueError, RuntimeError):
                diff_preview = ""
                diff_truncated = True
            if len(names) > 60_000:
                raise ValueError("candidate file list exceeds the preview limit")
            files = _parse_name_status_z(names)
            review = run.get("review") or {}
            delivery = run.get("delivery") or {}
            local_publication = run.get("local_publication")
            project = None
            if run.get("project_id"):
                from mcp_lab.projects import get_project

                bound = get_project(run["project_id"])
                project = {
                    "project_id": bound.id,
                    "repository": bound.repository,
                    "mode": bound.mode,
                }
            return {
                "run_id": run_id,
                "status": run["status"],
                "workspace_id": run["workspace_id"],
                **{key: run[key] for key in ("spec_change", "spec_revision", "spec_sha256") if key in run},
                "base_commit": run["base_commit"],
                "verified_tree": tree,
                "head_preflight": _head_preflight(run, checkout, home),
                "patch_sha256": hashlib.sha256(_read_patch(patch)).hexdigest(),
                "files": files,
                "diff_stat": diff_stat,
                "diff_preview": diff_preview,
                "diff_truncated": diff_truncated,
                "review": {
                    "decision": review.get("decision"),
                    "verified_tree": review.get("verified_tree"),
                    "summary": review.get("summary"),
                },
                "project": project,
                "pull_request": delivery.get("pull_request"),
                "local_publication": local_publication,
                "publication_started": bool(delivery or local_publication),
            }


_EXPORT_PAGE_BYTES = 8192


def _validate_export_page(offset: int | None, expected: str | None) -> None:
    if offset is None:
        if expected is not None:
            raise ValueError("expected_payload_sha256 requires page_offset")
        return
    if type(offset) is not int or offset < 0 or offset % _EXPORT_PAGE_BYTES:
        raise ValueError("page_offset must be a nonnegative multiple of 8192")
    if expected is not None and (
        not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)
    ):
        raise ValueError("expected_payload_sha256 must be a lowercase SHA-256 digest")
    if offset and expected is None:
        raise ValueError("continuation requires expected_payload_sha256")


def _export_page(payload: dict[str, Any], offset: int, expected: str | None) -> dict[str, Any]:
    # Revalidate the complete export on each call; no mutable cache.
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _payload_page(
        raw, offset, expected, format_name="json-utf8-base64-v1", label="export",
        identity={"run_id": payload["run_id"], "verified_tree": payload["verified_tree"]},
    )


def _payload_page(
    raw: bytes, offset: int, expected: str | None, *,
    format_name: str, label: str, identity: dict[str, Any],
) -> dict[str, Any]:
    digest = hashlib.sha256(raw).hexdigest()
    if expected is not None and expected != digest:
        raise ValueError(f"{label} payload changed; restart from page_offset=0")
    if offset >= len(raw):
        raise ValueError(f"page_offset is beyond the {label} payload")
    end = min(offset + _EXPORT_PAGE_BYTES, len(raw))
    return {
        "format": format_name,
        **identity,
        "payload_sha256": digest,
        "total_bytes": len(raw),
        "offset": offset,
        "next_offset": end if end < len(raw) else None,
        "data": base64.b64encode(raw[offset:end]).decode("ascii"),
    }


def export_run(
    run_id: str, *, require_beads_attempt: str | None = None,
    page_offset: int | None = None, expected_payload_sha256: str | None = None,
) -> dict[str, Any]:
    """Export verified text-file operations, optionally in bounded transport pages."""
    _validate_export_page(page_offset, expected_payload_sha256)
    with _locked_run(run_id) as (directory, run):
        if require_beads_attempt is not None and run.get("beads_attempt") != require_beads_attempt:
            raise ValueError("the attempt is no longer current; re-claim the task")
        if run.get("local_publication"):
            raise ValueError("this run already has a local Git publication receipt")
        review = run.get("review") or {}
        if run.get("status") != "verified" or review.get("decision") != "approved":
            raise ValueError("publication export requires a verified run and approved review")
        expected_tree = review.get("verified_tree")
        if not isinstance(expected_tree, str) or expected_tree not in {
            (run.get("attempts") or [{}])[-1].get("verified_tree"),
        }:
            raise ValueError("the review does not match the latest verified tree")
        project_id = run.get("project_id")
        if not isinstance(project_id, str):
            raise ValueError("attach this workspace to a GitHub project before publication")
        from mcp_lab.projects import get_project

        project = get_project(project_id)
        if (
            not project.repository
            or project.workspace_id != run.get("workspace_id")
        ):
            raise ValueError("the run needs a GitHub project binding to its registered workspace")
        repository = repository_name(project.repository)
        with _workflow_scratch(directory) as stage:
            checkout, home, patch, tree = _snapshot(directory, stage, run)
            if tree != expected_tree:
                raise ValueError("the exported candidate does not match the approved tree")
            names = _git(
                checkout, home, "diff", "--cached", "--no-ext-diff",
                "--no-textconv", "--name-status", "-z", "--",
                exact_text=True,
            )
            if len(names) > 60_000:
                raise ValueError("candidate file list exceeds the export limit")
            changes = _parse_name_status_z(names)
            if not changes:
                raise ValueError("the verified candidate contains no changed files")
            exported: list[dict[str, Any]] = []
            total_bytes = 0
            write_paths: list[str] = []
            for change in changes:
                status = change["status"]
                if status[0] == "D":
                    exported.append({"action": "delete", "path": change["path"]})
                    continue
                if status[0] == "R":
                    exported.append({"action": "delete", "path": change["old_path"]})
                write_paths.append(change["path"])
            contents_by_sha: dict[str, str] = {}
            if write_paths:
                # One ls-files call for every write path and one cat-file
                # --batch for every blob: export cost stays O(1) subprocesses
                # instead of two per file.
                staged = _git(
                    checkout, home, "--literal-pathspecs", "ls-files",
                    "--stage", "-z", "--", *write_paths, exact_text=True,
                )
                if staged and (not staged.endswith("\0") or "\0\0" in staged):
                    raise ValueError("Git returned an incomplete staged file list")
                records: dict[str, tuple[str, str, str]] = {}
                for record in staged.split("\0"):
                    if not record:
                        continue
                    try:
                        metadata, listed_path = record.split("\t", 1)
                        mode, blob_sha, stage_index = metadata.split(" ")
                    except ValueError as exc:
                        raise ValueError("Git returned an invalid staged file record") from exc
                    records[listed_path] = (mode, blob_sha, stage_index)
                missing = next((path for path in write_paths if path not in records), None)
                if missing is not None:
                    raise ValueError(f"candidate file is not staged: {missing}")
                blob_shas = [records[path][1] for path in write_paths]
                batch = _git_large(
                    checkout, home, "cat-file", "--batch",
                    max_output_bytes=_EXPORT_AGGREGATE_LIMIT + 128 * 1024,
                    input="\n".join(blob_shas) + "\n",
                )
                contents_by_sha = _parse_cat_file_batch(batch, blob_shas)
            for path in write_paths:
                mode, blob_sha, stage_index = records[path]
                if (
                    stage_index != "0"
                    or mode not in {"100644", "100755"}
                    or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", blob_sha)
                ):
                    raise ValueError("only staged regular text files can be exported to GitHub")
                content = contents_by_sha[blob_sha]
                if "\x00" in content or "\ufffd" in content:
                    raise ValueError(f"candidate file is binary or not valid UTF-8: {path}")
                payload = content.encode("utf-8")
                payload_size = len(payload)
                if payload_size > _EXPORT_FILE_LIMIT:
                    raise ValueError(f"candidate file exceeds the 256 KiB export limit: {path}")
                digest = hashlib.sha1 if len(blob_sha) == 40 else hashlib.sha256
                computed_blob_sha = digest(
                    b"blob " + str(payload_size).encode("ascii") + b"\0" + payload
                ).hexdigest()
                if computed_blob_sha != blob_sha:
                    raise ValueError(f"candidate file bytes do not match the Git index blob: {path}")
                total_bytes += payload_size
                if total_bytes > _EXPORT_AGGREGATE_LIMIT:
                    raise ValueError("candidate export exceeds the 2 MiB aggregate limit")
                exported.append({
                    "action": "write",
                    "path": path,
                    "mode": mode,
                    "content": content,
                    "blob_sha": blob_sha,
                    "size_bytes": payload_size,
                })
            payload = {
                "run_id": run_id,
                "workspace_id": run["workspace_id"],
                "project_id": project.id,
                "repository": repository,
                "base_commit": run["base_commit"],
                "verified_tree": tree,
                "patch_sha256": hashlib.sha256(_read_patch(patch)).hexdigest(),
                "branch_hint": f"mcp-lab/run-{run_id[:12]}",
                "files": exported,
                "total_bytes": total_bytes,
                "review": {
                    "decision": review.get("decision"),
                    "verified_tree": review.get("verified_tree"),
                    "summary": review.get("summary"),
                },
            }
            if page_offset is not None:
                return _export_page(payload, page_offset, expected_payload_sha256)
            return payload


def publish_local_run(
    run_id: str,
    *,
    require_beads_attempt: str | None = None,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Publish an approved candidate as a local Git branch through the host broker."""
    if confirmed is not True:
        raise ValueError("local Git publication requires explicit confirmation")
    from mcp_lab.broker import BrokerClient, broker_socket_from_environment
    from mcp_lab.projects import projects_for_workspace

    socket_path = broker_socket_from_environment()
    if socket_path is None:
        raise ValueError("local Git publication requires the configured Host Execution Broker")

    with _locked_run(run_id) as (directory, run):
        if require_beads_attempt is not None and run.get("beads_attempt") != require_beads_attempt:
            raise ValueError("Beads attempt lease is stale or does not belong to this caller")
        if run.get("status") != "verified":
            raise ValueError("only a verified run can be published locally")
        if run.get("delivery"):
            raise ValueError("GitHub publication has already started for this run")
        # A GitHub project can be attached after a workspace-only claim.
        projects = projects_for_workspace(run["workspace_id"])
        if run.get("project_id") and not any(p.id == run["project_id"] for p in projects):
            raise ValueError("the run's project binding no longer matches this workspace")
        if (run.get("mcp_workflow") or {}).get("destination") is not None or any(p.repository for p in projects):
            raise ValueError("local branch publication is only available when no GitHub repository is bound")
        review = run.get("review") or {}
        if review.get("decision") != "approved":
            raise ValueError("independent review must approve the candidate before local publication")
        attempts = run.get("attempts") or []
        if not attempts:
            raise ValueError("verified run has no recorded attempt")
        attempt = attempts[-1]
        attempt_id = attempt.get("id")
        expected_tree = attempt.get("verified_tree")
        if not isinstance(attempt_id, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt_id):
            raise ValueError("verified attempt ID is missing or invalid")
        if not isinstance(expected_tree, str) or review.get("verified_tree") != expected_tree:
            raise ValueError("review does not cover the current verified tree")
        branch = f"mcp-lab/run-{run_id}-attempt-{attempt_id}"
        identity = {
            "workspace_id": run["workspace_id"],
            "attempt_id": attempt_id,
            "branch": branch,
            "base_commit": run["base_commit"],
            "tree_sha": expected_tree,
        }

        def matches_publication(record: Any) -> bool:
            return (
                isinstance(record, dict)
                and all(record.get(key) == value for key, value in identity.items())
                and record.get("worktree_modified") is False
                and record.get("index_modified") is False
                and record.get("conflicts_checked") is True
                and isinstance(record.get("commit_sha"), str)
                and len(record["commit_sha"]) == len(expected_tree)
                and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", record["commit_sha"]) is not None
            )

        previous = run.get("local_publication")
        if previous is None and run.get("beads_outcome") is not None:
            raise ValueError("task run is finished; cannot add a local publication to its recorded outcome")
        if previous is not None:
            if isinstance(previous, dict) and previous.get("attempt_id") != attempt_id:
                raise ValueError("this run already has a local publication receipt for a different attempt")
            if not matches_publication(previous) or previous.get("status") != "published":
                raise ValueError("this run already has a different local publication receipt")

        with _workflow_scratch(directory) as stage:
            _, _, patch_path, tree = _snapshot(directory, stage, run)
            if tree != expected_tree:
                raise ValueError("candidate tree changed after independent review")
            request = {
                "operation": "workspace.git.publish",
                "workspace_id": run["workspace_id"],
                "run_id": run_id,
                "attempt_id": attempt_id,
                "base_commit": run["base_commit"],
                "verified_tree": tree,
                "confirmed": True,
            }
            if previous is None:
                request["patch_b64"] = base64.b64encode(_read_patch(patch_path)).decode("ascii")
                if require_beads_attempt is not None:
                    from mcp_lab.developer import _require_native_owner

                    # The stored attempt can outlive a native Beads reassignment.
                    principal = run.get("beads_principal")
                    if not principal or not run.get("beads_task"):
                        raise ValueError("local publication requires the current Beads task owner")
                    _require_native_owner(run, principal)
            else:
                # A recorded publication is verification-only. Never send a
                # patch that an older broker could use to recreate a deleted ref.
                request["expected_commit"] = previous["commit_sha"]
            result = BrokerClient(socket_path, timeout=90.0).call(request)

        if not matches_publication(result) or result.get("status") not in ("created", "existing"):
            raise ValueError("host broker returned an invalid local publication receipt")

        if previous is not None:
            if result["status"] != "existing" or result["commit_sha"] != previous["commit_sha"]:
                raise ValueError("this run already has a different local publication receipt")
            return {
                "run_id": run_id,
                "status": run["status"],
                "changed": False,
                "local_publication": previous,
                "review": run.get("review"),
            }
        timestamp = time.time()
        receipt = {
            "status": "published",
            **identity,
            "commit_sha": result["commit_sha"],
            "published_at": timestamp,
            "confirmed_at": timestamp,
            "worktree_modified": False,
            "index_modified": False,
            "conflicts_checked": True,
        }
        run["local_publication"] = receipt
        _save(directory, run)
        return {
            "run_id": run_id,
            "status": run["status"],
            "changed": True,
            "local_publication": receipt,
            "review": run.get("review"),
        }


def record_external_publication(
    run_id: str,
    *,
    repository: str,
    base: str,
    base_commit: str,
    branch: str,
    commit_sha: str,
    tree_sha: str,
    pull_request_url: str,
    draft: bool,
    confirmed: bool,
    require_beads_attempt: str | None = None,
) -> dict[str, Any]:
    """Record a Draft PR created by ChatGPT's connected GitHub integration."""
    if not confirmed:
        raise ValueError("recording publication requires explicit user confirmation")
    repository = repository_name(repository)
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base_commit):
        raise ValueError("publication base commit is invalid")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit_sha):
        raise ValueError("publication commit SHA is invalid")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree_sha):
        raise ValueError("publication tree SHA is invalid")
    expected_branch = f"mcp-lab/run-{run_id[:12]}"
    if branch != expected_branch:
        raise ValueError("publication branch does not match the run's deterministic branch hint")
    if not isinstance(base, str) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,255}", base):
        raise ValueError("publication base branch is invalid")
    branch_parts = base.split("/")
    if (
        base.startswith(("/", "-", "."))
        or base.endswith(("/", "."))
        or ".." in base
        or "//" in base
        or "@{" in base
        or any(
            not part
            or part.startswith(".")
            or part.endswith(".")
            or part.endswith(".lock")
            for part in branch_parts
        )
    ):
        raise ValueError("publication base branch is invalid")
    if draft is not True:
        raise ValueError("the connected GitHub publication must be a Draft PR")
    if not isinstance(pull_request_url, str) or len(pull_request_url) > 1024:
        raise ValueError("publication pull request URL is invalid")
    # GitHub preserves owner/repository display case in URLs. Bind the
    # whole URL to this repository and retain one canonical retry receipt.
    match = re.fullmatch(
        rf"(?ai:https://github\.com/{re.escape(repository)})/pull/([1-9][0-9]{{0,11}})",
        pull_request_url,
    )
    if not match:
        raise ValueError("publication URL must point to a pull request in the bound GitHub repository")
    number_text = match.group(1)
    pull_request_number = int(number_text)
    canonical_pull_request_url = f"https://github.com/{repository}/pull/{number_text}"
    with _locked_run(run_id) as (directory, run):
        if require_beads_attempt is not None and run.get("beads_attempt") != require_beads_attempt:
            raise ValueError("the attempt is no longer current; re-claim the task")
        if run.get("local_publication"):
            raise ValueError("this run already has a local Git publication receipt")
        review = run.get("review") or {}
        latest_tree = (run.get("attempts") or [{}])[-1].get("verified_tree")
        if (
            run.get("status") != "verified"
            or review.get("decision") != "approved"
            or review.get("verified_tree") != latest_tree
            or tree_sha != latest_tree
            or base_commit != run.get("base_commit")
        ):
            raise ValueError("publication does not match the approved verified tree and source base")
        project_id = run.get("project_id")
        if not isinstance(project_id, str):
            raise ValueError("the run has no registered GitHub project binding")
        from mcp_lab.projects import get_project

        project = get_project(project_id)
        if (
            project.repository is None
            or repository_name(project.repository) != repository
            or project.workspace_id != run.get("workspace_id")
        ):
            raise ValueError("publication repository does not match the registered project binding")
        receipt = {
            "provider": "github-connector",
            "repository": repository,
            "base": base,
            "base_commit": base_commit,
            "branch": branch,
            "commit": commit_sha,
            "tree": tree_sha,
            "pull_request": {
                "url": canonical_pull_request_url,
                "number": pull_request_number,
                "draft": True,
            },
        }
        previous = run.get("delivery")
        if previous is not None:
            if previous != receipt:
                raise ValueError("this run already has a different publication receipt")
            return {"run_id": run_id, "changed": False, "delivery": previous}
        run["delivery"] = receipt
        _save(directory, run)
        return {"run_id": run_id, "changed": True, "delivery": receipt}


def publish_run(
    run_id: str, repository: str, base: str, confirmed: bool, *,
    require_beads_attempt: str | None = None,
    expected_tree: str | None = None,
) -> dict[str, Any]:
    if not confirmed:
        raise ValueError("publishing pushes a branch and creates a draft PR; pass --confirm")
    repository = repository_name(repository)
    with _locked_run(run_id) as (directory, run):
        if require_beads_attempt is not None and run.get("beads_attempt") != require_beads_attempt:
            raise ValueError("the attempt is no longer current; re-claim the task")
        if run.get("local_publication"):
            raise ValueError("this run already has a local Git publication receipt")
        review = run.get("review", {})
        if run["status"] != "verified" or review.get("decision") != "approved":
            raise ValueError("delivery requires a verified run and an approved independent review")
        scoped = run.get("mcp_workflow")
        if scoped and (
            not expected_tree or scoped.get("destination") != [repository, base]
        ):
            raise ValueError("MCP delivery requires its configured destination and reviewed tree")
        if expected_tree is not None and review.get("verified_tree") != expected_tree:
            raise ValueError("the review has changed since publication was previewed")
        delivery = run.get("delivery")
        if delivery and (delivery["repository"], delivery["base"]) != (repository, base):
            raise ValueError("this run is already bound to another delivery destination")
        if delivery and delivery.get("pull_request"):
            return run
        if run.get("project_id"):
            from mcp_lab.projects import resolve_local_project

            project = resolve_local_project(run["project_id"])
            if project.repository != repository or project.workspace_id != run["workspace_id"]:
                raise ValueError("the run's attached project does not match the GitHub delivery destination")

        gh = _github_cli()
        with _workflow_scratch(directory) as stage:
            checkout, home, _, tree = _snapshot(directory, stage, run)
            if tree != review.get("verified_tree"):
                raise ValueError("the reviewer did not approve this exact tree")
            _git(checkout, home, "check-ref-format", f"refs/heads/{base}")
            identity = [repository, base, run["base_commit"], tree]
            if run.get("beads_task") or run.get("spec_change"):
                identity += [run.get("beads_task"), run.get("spec_change")]
            key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
            branch = delivery["branch"] if delivery else f"mcp-lab/change-{key}"
            if base == branch:
                raise ValueError("the base must be different from the delivery branch")
            stamp = delivery["commit_date"] if delivery else (
                "@" + _git(checkout, home, "show", "-s", "--format=%ct", run["base_commit"]) + " +0000"
            )
            message = delivery.get("commit_message", f"MCP Lab workflow {run_id}") if delivery else f"MCP Lab verified change {key}"
            identity = {
                "GIT_AUTHOR_NAME": "MCP Lab", "GIT_AUTHOR_EMAIL": "mcp-lab@users.noreply.github.com",
                "GIT_COMMITTER_NAME": "MCP Lab", "GIT_COMMITTER_EMAIL": "mcp-lab@users.noreply.github.com",
                "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp,
            }
            commit = _git(
                checkout, home, "commit-tree", tree, "-p", run["base_commit"], "-m", message,
                environment=identity,
            )
            if delivery and commit != delivery["commit"]:
                raise RuntimeError("could not reconstruct the recorded delivery commit")
            gh_env = _github_environment(gh)
            git_env = gh_env | {
                "GIT_ALLOW_PROTOCOL": "https",
                "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_0": "credential.helper", "GIT_CONFIG_VALUE_0": "",
                "GIT_CONFIG_KEY_1": "credential.helper", "GIT_CONFIG_VALUE_1": f"!{shlex.quote(gh)} auth git-credential",
            }
            endpoint = f"repos/{repository}/pulls"
            url = f"https://github.com/{repository}.git"
            if not delivery:
                delivery = {
                    "repository": repository, "base": base, "branch": branch,
                    "commit": commit, "commit_date": stamp, "commit_message": message,
                }
                run["delivery"] = delivery
                _save(directory, run)
            existing = _find_pr(gh, home, gh_env, delivery)
            if existing is None:
                heads = _remote_heads(checkout, home, git_env, url, base, branch)
                if heads.get(f"refs/heads/{base}") != run["base_commit"]:
                    raise ValueError("the GitHub base branch moved or does not match the verified base")
                target = f"refs/heads/{branch}"
                if target not in heads:
                    _git(
                        checkout, home, "push", f"--force-with-lease={target}:", url, f"{commit}:{target}",
                        environment=git_env,
                    )
                elif heads[target] != commit:
                    raise ValueError("the delivery branch already points at a different commit")
                heads = _remote_heads(checkout, home, git_env, url, base, branch)
                if heads.get(f"refs/heads/{base}") != run["base_commit"] or heads.get(target) != commit:
                    raise ValueError("the GitHub refs changed before creating the draft PR")
                payload = stage / "pull-request.json"
                title = f"MCP Lab change {key[:12]}"
                body = f"Verified locally and approved in MCP Lab.\n\nBase: `{run['base_commit']}`\nReviewed tree: `{tree}`"
                if run.get("beads_task"):
                    body += f"\nBeads task: `{run['beads_task']}`"
                if run.get("spec_change"):
                    body += f"\nOpenSpec change: `{run['spec_change']}`"
                _write(payload, json.dumps({
                    "title": title, "head": branch, "base": base, "draft": True, "body": body,
                }).encode())
                created = _github(gh, home, gh_env, "--method", "POST", endpoint, "--input", str(payload))
                existing = _matching_pr([created], repository, base, branch, commit)
                if existing is None or existing.get("draft") is not True:
                    raise RuntimeError("GitHub did not return the expected draft pull request")
            _record_pr(directory, run, existing)
            return run
