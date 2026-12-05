"""Publish an approved workflow tree through an explicitly chosen GitHub repository."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import tempfile
from pathlib import Path
from typing import Any

from mcp_lab._process import run_bounded_process
from mcp_lab.orchestrator import _environment, _git, _locked_run, _save, _snapshot, _write

_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}")


def _github(gh: str, home: Path, environment: dict[str, str], *args: str) -> Any:
    result = run_bounded_process(
        [gh, "api", "--hostname", "github.com", *args],
        cwd=home, environment=_environment(home) | environment,
        timeout_seconds=90, max_total_output_bytes=1024 * 1024,
    )
    if result.returncode:
        raise RuntimeError(f"GitHub API request failed (exit {result.returncode}); check authentication and repository access")
    return json.loads(result.stdout)


def _github_environment(gh: str) -> dict[str, str]:
    config = os.environ.get("GH_CONFIG_DIR") or str(
        Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "gh"
    )
    return {
        "PATH": os.pathsep.join((str(Path(gh).parent), os.defpath)),
        "GH_CONFIG_DIR": config,
        "GH_PROMPT_DISABLED": "1",
        "GH_HOST": "github.com",
        **{key: os.environ[key] for key in ("GH_TOKEN", "GITHUB_TOKEN") if os.environ.get(key)},
    }


def _remote_heads(checkout: Path, home: Path, environment: dict[str, str], url: str, base: str, branch: str) -> dict[str, str]:
    output = _git(
        checkout, home, "ls-remote", "--refs", url, f"refs/heads/{base}", f"refs/heads/{branch}",
        environment=environment,
    )
    return {ref: sha for sha, ref in (line.split("\t") for line in output.splitlines())}


def _matching_pr(rows: Any, repository: str, branch: str, commit: str) -> dict[str, Any] | None:
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("unexpected GitHub pull request list")
    for row in rows:
        head = row.get("head") or {}
        if head.get("ref") == branch and (head.get("repo") or {}).get("full_name", "").lower() == repository:
            if head.get("sha") != commit:
                raise ValueError("existing pull request points at a different commit")
            return row
    return None


def publish_run(run_id: str, repository: str, base: str, confirmed: bool) -> dict[str, Any]:
    if not confirmed:
        raise ValueError("publishing pushes a branch and creates a draft PR; pass --confirm")
    if not _REPOSITORY.fullmatch(repository) or repository.split("/")[1] in {".", ".."}:
        raise ValueError("specify the GitHub repository as owner/name")
    repository = repository.lower()
    with _locked_run(run_id) as (directory, run):
        review = run.get("review", {})
        if run["status"] != "verified" or review.get("decision") != "approved":
            raise ValueError("delivery requires a verified run and an approved independent review")
        delivery = run.get("delivery")
        if delivery and (delivery["repository"], delivery["base"]) != (repository, base):
            raise ValueError("this run is already bound to another delivery destination")
        if delivery and delivery.get("pull_request"):
            return run

        gh = shutil.which("gh")
        if gh is None:
            raise ValueError("GitHub delivery requires the gh CLI")
        gh = str(Path(gh).resolve())
        with tempfile.TemporaryDirectory(prefix="publish-", dir=directory) as temporary:
            stage = Path(temporary)
            checkout, home, _, tree = _snapshot(directory, stage, run)
            if tree != review.get("verified_tree"):
                raise ValueError("the reviewer did not approve this exact tree")
            _git(checkout, home, "check-ref-format", f"refs/heads/{base}")
            key = hashlib.sha256(json.dumps([repository, base, run["base_commit"], tree]).encode()).hexdigest()[:24]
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
            owner = repository.split("/")[0]
            endpoint = f"repos/{repository}/pulls"
            url = f"https://github.com/{repository}.git"
            existing = _matching_pr(_github(
                gh, home, gh_env, "--method", "GET", endpoint,
                "-f", f"head={owner}:{branch}", "-f", f"base={base}", "-f", "state=all",
            ), repository, branch, commit)
            if not delivery:
                delivery = {
                    "repository": repository, "base": base, "branch": branch,
                    "commit": commit, "commit_date": stamp, "commit_message": message,
                }
                run["delivery"] = delivery
                _save(directory, run)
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
                _write(payload, json.dumps({
                    "title": title, "head": branch, "base": base, "draft": True, "body": body,
                }).encode())
                created = _github(gh, home, gh_env, "--method", "POST", endpoint, "--input", str(payload))
                existing = _matching_pr([created], repository, branch, commit)
                if existing is None or existing.get("draft") is not True:
                    raise RuntimeError("GitHub did not return the expected draft pull request")
            if not isinstance(existing.get("html_url"), str) or not re.fullmatch(
                rf"https://github\.com/{re.escape(repository)}/pull/[1-9][0-9]*",
                existing["html_url"], re.IGNORECASE,
            ):
                raise ValueError("unexpected GitHub pull request URL")
            delivery["pull_request"] = existing["html_url"]
            _save(directory, run)
            return run
