#!/usr/bin/env python3
"""Safely reconcile an approved MCP Lab Draft PR and prepare an operator sync."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mcp_lab._process import run_bounded_process

REPOSITORY = "Joka-kun/mcp-lab"
BASE_BRANCH = "main"
OUTPUT_LIMIT = 1 << 20
SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
RUN_RE = re.compile(r"^[0-9a-f]{32}$")


class ReleaseError(Exception):
    pass


def run(root: Path, argv: list[str], *, timeout: float = 30) -> str:
    try:
        result = run_bounded_process(
            argv, cwd=root, environment={"PATH": os.defpath + os.pathsep + str(Path.home() / ".local/bin"), "HOME": str(Path.home()),
            "LC_ALL": "C.UTF-8", "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0"},
            timeout_seconds=timeout, max_total_output_bytes=OUTPUT_LIMIT,
        )
    except Exception as exc:
        raise ReleaseError(f"command failed ({type(exc).__name__})") from exc
    if result.returncode:
        raise ReleaseError(f"command failed: {argv[0]} (exit {result.returncode})")
    if result.stdout_truncated:
        raise ReleaseError("command output exceeded the safety limit")
    return result.stdout.strip()


def json_command(root: Path, argv: list[str]) -> object:
    try:
        return json.loads(run(root, argv))
    except (ValueError, json.JSONDecodeError) as exc:
        raise ReleaseError("unexpected structured response") from exc


def git(root: Path, *args: str) -> str:
    return run(root, ["git", *args])


def gh(root: Path, *args: str) -> object:
    return json_command(root, ["gh", *args])


def validate(args: argparse.Namespace) -> str:
    if not RUN_RE.fullmatch(args.run_id):
        raise ReleaseError("invalid run id")
    for value, label in ((args.base, "base"), (args.head, "head"), (args.tree, "tree")):
        if not SHA_RE.fullmatch(value):
            raise ReleaseError(f"invalid expected {label} SHA")
    if len({len(args.base), len(args.head), len(args.tree)}) != 1:
        raise ReleaseError("inconsistent Git object formats")
    if args.base == args.head:
        raise ReleaseError("base and head must differ")
    return f"mcp-lab/run-{args.run_id[:12]}"


def find_pr(root: Path, branch: str) -> dict:
    rows = gh(root, "pr", "list", "--repo", REPOSITORY, "--head", branch,
              "--base", BASE_BRANCH, "--state", "all", "--json",
              "number,url,state,isDraft,headRefOid,baseRefOid,headRefName,baseRefName")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise ReleaseError("expected exactly one matching pull request")
    pr = rows[0]
    if pr.get("headRefName") != branch or pr.get("baseRefName") != BASE_BRANCH:
        raise ReleaseError("pull request identity mismatch")
    return pr


def workflows(root: Path, sha: str, event: str) -> dict[str, int]:
    """Resolve both workflow files at the exact revision, including newer reruns."""
    evidence = {}
    for workflow in ("ci.yml", "secrets.yml"):
        endpoint = f"repos/{REPOSITORY}/actions/workflows/{workflow}/runs"
        response = gh(root, "api", f"{endpoint}?event={event}&head_sha={sha}&per_page=1")
        runs = response.get("workflow_runs") if isinstance(response, dict) else None
        if not isinstance(runs, list) or not runs or not isinstance(runs[0], dict):
            return {}
        latest = runs[0]
        if (latest.get("head_sha") != sha or latest.get("event") != event
                or latest.get("status") != "completed" or latest.get("conclusion") != "success"
                or type(latest.get("id")) is not int
                or (event == "push" and latest.get("head_branch") != BASE_BRANCH)):
            return {}
        evidence[workflow] = latest["id"]
    return evidence


def verify_commit(root: Path, sha: str, tree: str, parents: list[str]) -> None:
    data = gh(root, "api", f"repos/{REPOSITORY}/git/commits/{sha}")
    if not isinstance(data, dict) or data.get("sha") != sha or (data.get("tree") or {}).get("sha") != tree:
        raise ReleaseError("commit or tree mismatch")
    if [p.get("sha") for p in data.get("parents", [])] != parents:
        raise ReleaseError("commit parents changed")


def inspect(root: Path, args: argparse.Namespace, branch: str) -> dict:
    pr = find_pr(root, branch)
    number = pr.get("number")
    if type(number) is not int or number < 1:
        raise ReleaseError("pull request number is invalid")
    details = gh(root, "api", f"repos/{REPOSITORY}/pulls/{number}")
    if not isinstance(details, dict):
        raise ReleaseError("unexpected pull request details")
    for field, ref, sha in (("head", branch, args.head), ("base", BASE_BRANCH, args.base)):
        side = details.get(field) or {}
        if (side.get("ref") != ref or side.get("sha") != sha
                or (side.get("repo") or {}).get("full_name", "").lower() != REPOSITORY.lower()):
            raise ReleaseError("published repository, branch or revision changed")
    verify_commit(root, args.head, args.tree, [args.base])
    remote = gh(root, "api", f"repos/{REPOSITORY}/branches/{BASE_BRANCH}")
    current = (remote.get("commit") or {}).get("sha")
    if details.get("merged") is True:
        if not current or current != details.get("merge_commit_sha") or not SHA_RE.fullmatch(current):
            raise ReleaseError("main no longer matches the pull request merge")
        verify_commit(root, current, args.tree, [args.base, args.head])
        evidence = workflows(root, current, "push")
        status = "merged-green" if evidence else "merged-awaiting-green"
    else:
        if current != args.base or details.get("state") != "open":
            raise ReleaseError("remote main moved or PR closed")
        evidence = workflows(root, args.head, "pull_request")
        status = "draft" if details.get("draft") else "ready-to-merge" if evidence else "awaiting-green"
    return {"number": number, "main": current, "status": status, "workflows": evidence}


def sync(root: Path, base: str, target: str) -> None:
    if (git(root, "branch", "--show-current") != BASE_BRANCH or git(root, "status", "--porcelain")
            or git(root, "rev-parse", "HEAD") not in {base, target}):
        raise ReleaseError("expected clean local main at the approved base or merge")
    url = git(root, "remote", "get-url", "origin").lower().removesuffix(".git")
    if url not in {f"https://github.com/{REPOSITORY.lower()}", f"git@github.com:{REPOSITORY.lower()}"}:
        raise ReleaseError("origin differs from the publication repository")
    git(root, "fetch", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main")
    if git(root, "rev-parse", "refs/remotes/origin/main") != target:
        raise ReleaseError("main moved during fetch")
    git(root, "merge", "--ff-only", target)
    if git(root, "rev-parse", "HEAD") != target or git(root, "status", "--porcelain"):
        raise ReleaseError("checkout did not reach clean merged main")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--base", required=True, help="expected base commit SHA")
    parser.add_argument("--head", required=True, help="expected published commit SHA")
    parser.add_argument("--tree", required=True, help="expected published tree SHA")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--confirm-merge", action="store_true")
    mode.add_argument("--confirm-sync", action="store_true")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    try:
        branch = validate(args)
        state = inspect(root, args, branch)
        number = str(state["number"])
        if args.confirm_merge and state["status"] == "draft":
            if not state["workflows"]:
                raise ReleaseError("draft checks are not green")
            run(root, ["gh", "pr", "ready", number, "--repo", REPOSITORY])
            state = inspect(root, args, branch)
        if args.confirm_merge and state["status"] == "ready-to-merge":
            run(root, ["gh", "pr", "merge", number, "--repo", REPOSITORY, "--merge",
                       "--match-head-commit", args.head], timeout=120)
            state = inspect(root, args, branch)
        if args.confirm_sync:
            if state["status"] != "merged-green":
                raise ReleaseError("sync requires a green merge commit on main")
            sync(root, args.base, state["main"])
            state["deployment_argv"] = ["scripts/compose-update.sh", "--confirm", "--expected-head", state["main"]]
        print(json.dumps({**state, "run_id": args.run_id, "tree": args.tree,
                          "repository": REPOSITORY, "branch": branch, "deployment_executed": False,
                          "sync_confirmed": args.confirm_sync}, sort_keys=True))
        if args.confirm_merge and not state["status"].startswith("merged-"):
            return 2
        return 0
    except ReleaseError as exc:
        print(f"release-reviewed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
