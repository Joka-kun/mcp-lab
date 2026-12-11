"""Repository-to-review tools for the canonical MCP server."""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError


_SOURCE_LIMIT = 60 * 1024
_IMAGE = re.compile(r"(?:[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,180}@)?sha256:[0-9a-f]{64}")
_REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")


def _worker_settings(workspace_id: str) -> tuple[str, list[str], dict[str, Any]]:
    from mcp_lab import orchestrator
    from mcp_lab.broker import broker_socket_from_environment
    from mcp_lab.git import run_git
    from mcp_lab.state import private_state_dir, resolve_workspace

    _, root = resolve_workspace(workspace_id)
    image = os.environ.get("MCP_LAB_WORKER_IMAGE", "")
    reviewer = os.environ.get("MCP_LAB_WORKER_REVIEWER", "")
    try:
        check = json.loads(os.environ.get("MCP_LAB_WORKER_CHECK", "null"))
        destinations = json.loads(os.environ.get("MCP_LAB_DELIVERY_DESTINATIONS", "{}"))
    except json.JSONDecodeError as exc:
        raise ValueError("invalid operator worker or delivery configuration") from exc
    if not _IMAGE.fullmatch(image):
        raise ValueError("configure an immutable MCP_LAB_WORKER_IMAGE on the server")
    if not isinstance(check, list) or not check or not all(
        isinstance(argument, str) and argument and "\0" not in argument for argument in check
    ):
        raise ValueError("MCP_LAB_WORKER_CHECK must be a non-empty JSON argument vector")
    orchestrator._workflow_executable(check[0], image)
    reviewer_path = PurePosixPath(reviewer)
    if (
        not reviewer_path.is_relative_to("/opt/mcp-lab-review")
        or reviewer_path == PurePosixPath("/opt/mcp-lab-review")
        or ".." in reviewer_path.parts
        or "\0" in reviewer
    ):
        raise ValueError("configure a trusted in-image executable under /opt/mcp-lab-review")
    orchestrator._workflow_executable(reviewer, image)
    if not isinstance(destinations, dict):
        raise ValueError("MCP_LAB_DELIVERY_DESTINATIONS must map workspace IDs to repository and base pairs")
    destination = destinations.get(workspace_id)
    if destination is not None:
        if (
            not isinstance(destination, list) or len(destination) != 2
            or not all(isinstance(item, str) for item in destination)
            or not _REPOSITORY.fullmatch(destination[0]) or not destination[1]
        ):
            raise ValueError("invalid GitHub repository and base for this workspace")
        run_git(root, private_state_dir(), "check-ref-format", f"refs/heads/{destination[1]}")
    if orchestrator.execution_mode() != orchestrator.EXECUTION_MODE_BROKER or broker_socket_from_environment() is None:
        raise ValueError("MCP workflow requires the configured Host Execution Broker")
    return image, check, {"reviewer": reviewer, "destination": destination}


def _get_workflow_run(run_id: str) -> dict[str, Any]:
    from mcp_lab import developer, orchestrator

    developer._validate_run(run_id)
    run = orchestrator.get_run(run_id)
    if not run.get("mcp_workflow"):
        raise ValueError("run was not created by the MCP workflow")
    return run


def _read_file(workspace_id: str, path: str, run_id: str | None) -> dict[str, Any]:
    from mcp_lab._process import ProcessRunnerError
    from mcp_lab.git import run_git
    from mcp_lab.projects import catalog_git_paths
    from mcp_lab.state import private_state_dir, resolve_workspace

    parts = path.split("/")
    if len(path) > 1024 or any(part in {"", ".", "..", ".git"} for part in parts) or any(
        ord(character) < 32 or ord(character) == 127
        for character in path
    ):
        raise ValueError("use a literal repository-relative file path")
    run = _get_workflow_run(run_id) if run_id is not None else None
    workspace, root = resolve_workspace(workspace_id, allow_name=True)
    if run is not None and run["workspace_id"] != workspace.id:
        raise ValueError("run belongs to a different workspace")
    if run is not None and run["workspace_path"] != str(root):
        raise ValueError("registered workspace path changed after the run started")
    home = private_state_dir()
    options = ("-c", f"safe.directory={root}") if catalog_git_paths(root) else ()
    revision = run["base_commit"] if run is not None else run_git(root, home, *options, "rev-parse", "HEAD")
    entry = run_git(root, home, *options, "--literal-pathspecs", "ls-tree", "-z", revision, "--", path)
    metadata, separator, name = entry.partition("\t")
    fields = metadata.split()
    if not separator or name != path + "\0" or len(fields) != 3:
        raise ValueError("only regular committed files are available")
    mode, kind, oid = fields
    if kind != "blob" or mode not in {"100644", "100755"}:
        raise ValueError("only regular committed files are available")
    try:
        content = run_git(root, home, *options, "cat-file", "blob", oid, exact_text=True)
    except ProcessRunnerError as exc:
        if exc.kind == "output_limit":
            raise ValueError("committed file exceeds the 60 KiB read limit") from exc
        raise
    except UnicodeDecodeError as exc:
        raise ValueError("only UTF-8 text files are available") from exc
    if len(content.encode("utf-8")) > _SOURCE_LIMIT:
        raise ValueError("committed file exceeds the 60 KiB read limit")
    if "\0" in content:
        raise ValueError("only UTF-8 text files are available")
    return {"workspace_id": workspace.id, "path": path, "revision": revision, "text": content}


def register_workflow_tools(server: MCPServer, require_write: Callable[[], None]) -> None:
    @server.tool()
    def dev_read_file(workspace_id: str, path: str, run_id: str | None = None) -> dict[str, Any]:
        """Read a committed text file. workspace_id accepts the workspace UUID or registered name."""
        try:
            require_write()
            return _read_file(workspace_id, path, run_id)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool()
    def dev_claim(task_id: str, workspace_id: str) -> dict[str, Any]:
        """Claim a Beads task using the operator's approved worker and test profile."""
        require_write()
        from mcp_lab import developer

        image, check, settings = _worker_settings(workspace_id)
        return developer.claim_task(
            task_id, workspace_id, developer.server_principal(),
            image, check, mcp_workflow=settings,
        )

    @server.tool()
    def dev_submit_patch(run_id: str, attempt_id: str, patch: str) -> dict[str, Any]:
        """Submit a UTF-8 diff of at most 2 MiB to the isolated verification workflow."""
        require_write()
        from mcp_lab import developer, orchestrator

        _get_workflow_run(run_id)
        if len(patch) > orchestrator._MAX_PATCH:
            raise ValueError("patch exceeds 2 MiB")
        return developer.submit_result(
            run_id, attempt_id=attempt_id, principal=developer.server_principal(),
            patch_content=patch.encode("utf-8"),
        )

    @server.tool()
    def dev_review(run_id: str, attempt_id: str) -> dict[str, Any]:
        """Run the operator's in-image reviewer against the exact verified tree."""
        require_write()
        from mcp_lab import developer, orchestrator

        run = _get_workflow_run(run_id)
        token = developer._require_attempt(run, attempt_id, developer.server_principal())
        result = orchestrator.review_run(run_id, run["mcp_workflow"]["reviewer"], require_beads_attempt=token)
        review = result.get("review", {})
        return {"run_id": run_id, **{
            key: review[key] for key in ("decision", "verified_tree", "summary", "error") if key in review
        }}

    @server.tool()
    def dev_publish_preview(run_id: str) -> dict[str, Any]:
        """Show the reviewed tree and candidate diff for explicit operator approval."""
        require_write()
        from mcp_lab import orchestrator

        _get_workflow_run(run_id)
        with orchestrator._locked_run(run_id) as (directory, run):
            review = run.get("review", {})
            if run["status"] != "verified" or review.get("decision") != "approved":
                raise ValueError("delivery requires a verified run and an approved independent review")
            tree = run["attempts"][-1]["verified_tree"]
            if tree != review.get("verified_tree"):
                raise ValueError("the reviewer did not approve this exact tree")
            patch = orchestrator._verified_patch(directory, run)
            destination = run["mcp_workflow"]["destination"]
            return {
                "run_id": run_id, "repository": destination[0] if destination else None,
                "base": destination[1] if destination else None,
                "base_commit": run["base_commit"], "verified_tree": tree, "draft": True,
                "patch_sha256": hashlib.sha256(patch).hexdigest(),
                "diff": patch[:_SOURCE_LIMIT].decode("utf-8", errors="replace"),
                "diff_truncated": len(patch) > _SOURCE_LIMIT,
                "review_summary": review.get("summary"),
            }

    @server.tool()
    def dev_heartbeat(run_id: str, attempt_id: str) -> dict[str, Any]:
        """Renew the lease on a task owned by this connection."""
        require_write()
        from mcp_lab import developer

        _get_workflow_run(run_id)
        return developer.heartbeat_work(run_id, principal=developer.server_principal(), attempt_id=attempt_id)

    @server.tool()
    def dev_resume(run_id: str, attempt_id: str) -> dict[str, Any]:
        """Resume a broker run owned by this connection."""
        require_write()
        from mcp_lab import developer

        _get_workflow_run(run_id)
        return developer.resume_work(run_id, principal=developer.server_principal(), attempt_id=attempt_id)

    @server.tool()
    def dev_complete(run_id: str, attempt_id: str) -> dict[str, Any]:
        """Close the task with its verified run receipt."""
        require_write()
        from mcp_lab import developer

        _get_workflow_run(run_id)
        return developer.complete_work(run_id, principal=developer.server_principal(), attempt_id=attempt_id)
