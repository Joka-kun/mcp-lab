"""Read GitHub CI evidence for a published workflow revision."""
from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from mcp_lab.github import _github, _github_environment, repository_name
from mcp_lab.orchestrator import get_run
from mcp_lab.state import private_state_dir
from mcp_lab.delivery import pull_request_url


def inspect_run_ci(run_id: str, required_checks: list[str]) -> dict[str, Any]:
    delivery = get_run(run_id).get("delivery") or {}
    url = pull_request_url(delivery)
    if not url:
        raise ValueError("CI inspection requires a published workflow pull request")
    repository = repository_name(delivery["repository"])
    pr = re.fullmatch(
        rf"https://github\.com/{re.escape(repository)}/pull/([1-9][0-9]*)",
        url, re.IGNORECASE,
    )
    commit = delivery["commit"]
    if pr is None or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit):
        raise ValueError("invalid recorded GitHub delivery")

    gh = shutil.which("gh")
    if gh is None:
        raise ValueError("CI inspection requires the gh CLI")
    gh = str(Path(gh).resolve())
    environment = _github_environment(gh)
    endpoint = f"repos/{repository}/pulls/{pr[1]}"
    result = {
        "commit": commit, "pull_request": url,
        "required_checks": list(dict.fromkeys(required_checks)), "checks": [],
    }
    with tempfile.TemporaryDirectory(prefix="ci-", dir=private_state_dir()) as temporary:
        home = Path(temporary)
        head = _read_head(gh, home, environment, endpoint)
        if head != commit:
            return dict(result, status="head_changed", current_head=head)
        response = _github(
            gh, home, environment, "--method", "GET",
            f"repos/{repository}/commits/{commit}/check-runs",
            "-f", "filter=latest", "-F", "per_page=100",
        )
        head = _read_head(gh, home, environment, endpoint)
        if head != commit:
            return dict(result, status="head_changed", current_head=head)

    rows = response.get("check_runs") if isinstance(response, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("unexpected GitHub check runs response")
    total = response.get("total_count")
    if type(total) is not int or total < len(rows):
        raise ValueError("unexpected GitHub check run count")
    checks = [
        {key: row.get(key) for key in ("name", "status", "conclusion")}
        for row in rows if row.get("head_sha") == commit
    ]
    names = result["required_checks"]
    required_names = set(names)
    required = [
        row for row in checks
        if isinstance(row["name"], str) and row["name"] in required_names
    ]
    present = {row["name"] for row in required}
    missing = [name for name in names if name not in present]
    status = "observed"
    if names:
        if any(row["status"] == "completed" and row["conclusion"] != "success" for row in required):
            status = "failure"
        elif total > len(rows):
            status = "incomplete"
        elif missing:
            status = "missing"
        elif any(row["status"] != "completed" for row in required):
            status = "pending"
        else:
            status = "success"
    return dict(result, status=status, current_head=head, checks=checks, missing_checks=missing)


def _read_head(gh: str, home: Path, environment: dict[str, str], endpoint: str) -> str:
    response = _github(gh, home, environment, "--method", "GET", endpoint)
    head = response.get("head") if isinstance(response, dict) else None
    if not isinstance(head, dict) or not isinstance(head.get("sha"), str):
        raise ValueError("unexpected GitHub pull request head")
    return head["sha"]
