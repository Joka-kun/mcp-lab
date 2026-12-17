"""MCP Lab's installed local control CLI."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mcp_lab import __version__
_BOOTSTRAP_COMPONENTS = ("beads", "openspec", "codebase-memory")


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _emit_native_result(result: Any) -> int:
    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)
    return result.returncode


def _parse_json_arguments(raw: str | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("--arguments must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("--arguments must be a JSON object")
    return parsed


def _require_delegation(project_root: Path) -> bool:
    """True when state operations must run inside the Core container.

    The decision is made against the registry this invocation actually operates
    on, so an explicit host-owned ``MCP_LAB_STATE_DIR`` runs locally even when an
    unrelated deployment on the host owns the default state root.
    """
    from mcp_lab import deploy
    if not deploy.container_owned_state(project_root, state_dir=deploy.invocation_state_root(project_root)):
        return False
    if shutil.which("docker") is None:
        raise ValueError(
            "the state root is owned by the container identity but Docker is not "
            "available; install Docker or run the command on the deployment host"
        )
    return True


def _restore_delegated(project_root: Path, reference: str) -> int:
    """Restore a backup in a deployed stack: stop Core, restore, restart, verify."""
    from mcp_lab import deploy
    deploy.stop_service(project_root, "mcp")
    returncode = 0
    try:
        result = deploy.delegate_state_command(project_root, ["backup", "restore", reference], timeout=900)
        _emit_native_result(result)
        returncode = result.returncode
    finally:
        try:
            deploy.start_service(project_root, "mcp")
        except deploy.DeployError as exc:
            print(f"mcp-lab: Core did not become ready after restore: {exc}", file=sys.stderr)
            if returncode == 0:
                returncode = 1
    return returncode


def _parser(*, version_only: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp-lab",
        description="Inspect, bootstrap and run the local MCP Lab platform.",
    )
    parser.add_argument("--version", action="version", version=f"mcp-lab {__version__}")
    if version_only:
        return parser
    parser.add_argument(
        "--root",
        type=Path,
        help="project root for local state (defaults to MCP_LAB_ROOT or the current directory)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    status = commands.add_parser("status", help="print the verified Core and Developer profile status")
    status.set_defaults(handler="status")

    doctor = commands.add_parser("doctor", help="read fixed host and state-directory indicators without initializing state")
    doctor.set_defaults(handler="doctor")

    _add_infra(commands)
    _add_backup(commands)

    restore_command = commands.add_parser("restore", help="restore MCP Lab state from a backup ID or path")
    restore_command.add_argument("backup", help="backup ID or absolute path")
    restore_command.set_defaults(handler="restore")

    _add_components(commands)

    bootstrap = commands.add_parser(
        "bootstrap",
        help="install the pinned native Developer Ecosystem binaries into project-local state",
    )
    bootstrap.add_argument("--profile", choices=("developer",), default="developer")
    bootstrap.set_defaults(handler="bootstrap")

    _add_documents(commands)
    _add_workspace(commands)

    _add_project(commands)

    _add_codebase(commands)

    _add_openspec(commands)

    _add_workflow(commands)

    _add_server_and_broker(commands)
    _add_deploy(commands)
    return parser


def _add_infra(commands):
    infrastructure = commands.add_parser("infra", help="read bounded host, network and Docker diagnostics")
    infra_commands = infrastructure.add_subparsers(dest="infra_action", required=True)
    infra_status = infra_commands.add_parser("status", help="report current runtime and network namespace")
    infra_status.set_defaults(handler="infra_status")
    infra_docker = infra_commands.add_parser("docker", help="list containers through the configured SSH context")
    infra_docker.set_defaults(handler="infra_docker")
    infra_targets = infra_commands.add_parser("targets", help="list registered infrastructure targets and grants")
    infra_targets.add_argument("--include-disabled", action="store_true")
    infra_targets.set_defaults(handler="infra_targets")
    infra_register = infra_commands.add_parser("register", help="register one read-only diagnostic target")
    infra_register.add_argument("name")
    infra_register.add_argument("--provider", choices=("linux", "docker"), required=True)
    infra_register.add_argument("--endpoint", required=True, help="local or a pinned ssh:// target")
    infra_register.add_argument("--host-key-sha256")
    infra_register.add_argument("--credential-ref")
    infra_register.add_argument("--operation", action="append", required=True, help="explicit read-only grant")
    infra_register.set_defaults(handler="infra_register")
    infra_policy = infra_commands.add_parser("policy", help="evaluate one target/operation policy without executing")
    infra_policy.add_argument("target_id")
    infra_policy.add_argument("operation_id")
    infra_policy.add_argument("--arguments", help="JSON object of normalized arguments")
    infra_policy.set_defaults(handler="infra_policy")
    infra_plan = infra_commands.add_parser("plan", help="authorize and persist one exact operation intent")
    infra_plan.add_argument("target_id")
    infra_plan.add_argument("operation_id")
    infra_plan.add_argument("--arguments", help="JSON object of normalized arguments")
    infra_plan.add_argument("--key", required=True, help="idempotency key, 8-128 safe characters")
    infra_plan.add_argument("--ttl", type=int, default=300, help="plan lifetime in seconds (30-900)")
    infra_plan.set_defaults(handler="infra_plan")
    infra_confirm = infra_commands.add_parser("confirm", help="consume the one-time token for a destructive/critical plan")
    infra_confirm.add_argument("plan_id")
    infra_confirm.add_argument("--token", required=True, help="64-hex confirmation token")
    infra_confirm.set_defaults(handler="infra_confirm")
    infra_recover = infra_commands.add_parser("recover", help="record the reviewed recovery path for a critical plan")
    infra_recover.add_argument("plan_id")
    infra_recover.add_argument("--recovery", required=True, help="JSON object describing the recovery path")
    infra_recover.set_defaults(handler="infra_recover")
    infra_execute = infra_commands.add_parser("execute", help="execute one confirmed plan through its adapter")
    infra_execute.add_argument("plan_id")
    infra_execute.set_defaults(handler="infra_execute")
    infra_reconcile = infra_commands.add_parser("reconcile", help="reconcile runs orphaned by a restart")
    infra_reconcile.set_defaults(handler="infra_reconcile")


def _add_backup(commands):
    backup = commands.add_parser("backup", help="create, list, verify or restore MCP Lab state")
    backup_commands = backup.add_subparsers(dest="backup_action", required=True)
    create = backup_commands.add_parser("create", help="create a backup (default: the state root's backups directory)")
    create.add_argument("path", type=Path, nargs="?", help="destination bundle; defaults to a generated ID under <state-root>/backups")
    options = create.add_mutually_exclusive_group()
    options.add_argument("--beads-backup", type=Path, help="include a quiesced backup produced by bd")
    options.add_argument("--sync-beads", nargs=2, metavar=("WORKSPACE_ID", "PRIVATE_BACKUP_DIR"))
    options.add_argument(
        "--beads-all", type=Path, metavar="PRIVATE_EXPORT_DIR",
        help="sync every registered workspace's native Beads backup into a private export directory",
    )
    create.add_argument("--beads-quiesced", action="store_true", help="confirm independent Beads writers are stopped")
    create.set_defaults(handler="backup")
    verify = backup_commands.add_parser("verify", help="verify a backup (default: the newest)")
    verify.add_argument("path", type=Path, nargs="?", help="backup ID or path; defaults to the newest backup")
    verify.set_defaults(handler="backup")
    backup_commands.add_parser("list", help="list backups, newest first").set_defaults(handler="backup")
    restore = backup_commands.add_parser("restore", help="restore a backup by ID or path")
    restore.add_argument("path", type=Path)
    restore.set_defaults(handler="backup")
    restore_beads = backup_commands.add_parser("restore-beads", help="restore a managed Beads store")
    restore_beads.add_argument("path", type=Path)
    restore_beads.add_argument("--workspace-id", required=True)
    restore_beads.add_argument("--beads-quiesced", action="store_true", help="confirm independent Beads writers are stopped")
    restore_beads.set_defaults(handler="backup")


def _add_components(commands):
    components = commands.add_parser("components", help="inspect or install upstream components")
    component_commands = components.add_subparsers(dest="component_action", required=True)
    component_list = component_commands.add_parser("list", help="list pinned components and local installation state")
    component_list.set_defaults(handler="components_list")
    install = component_commands.add_parser("install", help="install one checksum-pinned candidate")
    install.add_argument("component", choices=_BOOTSTRAP_COMPONENTS)
    install.add_argument("--version", help="stage another explicitly catalogued version")
    install.set_defaults(handler="components_install")
    health = component_commands.add_parser("health", help="verify integrity and run a bounded version check")
    health.add_argument("component", choices=_BOOTSTRAP_COMPONENTS, nargs="?")
    health.set_defaults(handler="components_health")
    activate = component_commands.add_parser("activate", help="activate an installed, healthy catalogued version")
    activate.add_argument("component", choices=_BOOTSTRAP_COMPONENTS)
    activate.add_argument("version")
    activate.add_argument("--confirm", action="store_true", help="confirm switching the active component version")
    activate.set_defaults(handler="components_activate")
    rollback = component_commands.add_parser("rollback", help="restore the previous healthy component version")
    rollback.add_argument("component", choices=_BOOTSTRAP_COMPONENTS)
    rollback.add_argument("--confirm", action="store_true", help="confirm switching to the previous version")
    rollback.set_defaults(handler="components_rollback")


def _add_documents(commands):
    documents = commands.add_parser("documents", help="read explicitly configured local document collections")
    document_commands = documents.add_subparsers(dest="documents_action", required=True)
    document_commands.add_parser("collections", help="list configured collection IDs").set_defaults(handler="documents_collections")
    document_list = document_commands.add_parser("list", help="list bounded metadata within one collection")
    document_list.add_argument("collection_id")
    document_list.add_argument("path", nargs="?", default="")
    document_list.set_defaults(handler="documents_list")
    document_read = document_commands.add_parser("read", help="read one bounded UTF-8 text document")
    document_read.add_argument("collection_id")
    document_read.add_argument("path")
    document_read.set_defaults(handler="documents_read")


def _add_workspace(commands):
    workspace = commands.add_parser("workspace", help="manage explicitly selected MCP Lab workspaces")
    workspace_commands = workspace.add_subparsers(dest="workspace_action", required=True)
    workspace_list = workspace_commands.add_parser("list", help="list registered workspace metadata")
    workspace_list.set_defaults(handler="workspace_list")
    workspace_add = workspace_commands.add_parser("add", help="register one existing absolute directory")
    workspace_add.add_argument("name")
    workspace_add.add_argument("path", type=Path)
    workspace_add.set_defaults(handler="workspace_add")
    workspace_rename = workspace_commands.add_parser("rename", help="rename workspace metadata in place")
    workspace_rename.add_argument("workspace_id", help="registered workspace ID")
    workspace_rename.add_argument("name", help="new workspace name")
    workspace_rename.add_argument("--confirm-name", required=True, help="exact current workspace name")
    workspace_rename.set_defaults(handler="workspace_rename")
    repair = workspace_commands.add_parser("repair", help="preview or reconnect a missing workspace path")
    repair.add_argument("workspace_id")
    repair.add_argument("destination", help="replacement Git root in the project catalog")
    repair.add_argument("--confirm-preview", metavar="SHA256", help="apply the reviewed preview")
    repair.add_argument("--allow-unverified", action="store_true", help="accept missing Git identity evidence")
    repair.set_defaults(handler="workspace_repair")
    store_migrate = workspace_commands.add_parser(
        "store-migrate", help="preview or move workspace-local Beads/OpenSpec data into private storage",
    )
    store_migrate.add_argument("workspace_id", help="registered workspace ID")
    store_migrate.add_argument("--confirm-preview", metavar="SHA256", help="apply the reviewed preview")
    store_migrate.set_defaults(handler="workspace_store_migrate")
    store_rollback = workspace_commands.add_parser(
        "store-rollback", help="undo a recorded migration while both copies are still unchanged",
    )
    store_rollback.add_argument("workspace_id", help="registered workspace ID")
    store_rollback.add_argument("--confirm", action="store_true", help="confirm restoring the workspace paths")
    store_rollback.set_defaults(handler="workspace_store_rollback")
    store_status = workspace_commands.add_parser("store-status", help="show the recorded migration receipt")
    store_status.add_argument("workspace_id", help="registered workspace ID")
    store_status.set_defaults(handler="workspace_store_status")
    workspace_remove = workspace_commands.add_parser(
        "remove", help="preview metadata-only unregister; pass --confirm-name to apply",
    )
    workspace_remove.add_argument("workspace_id", help="registered workspace ID")
    workspace_remove.add_argument(
        "--confirm-name", help="exact current workspace name; required to unregister metadata",
    )
    workspace_remove.set_defaults(handler="workspace_remove")


def _add_project(commands):
    project = commands.add_parser("project", help="attach and inspect an explicit Git project")
    project.set_defaults(handler="project")
    project_commands = project.add_subparsers(dest="project_action", required=True)
    project_attach = project_commands.add_parser("attach", help="attach a local, GitHub or hybrid repository")
    project_attach.add_argument("name")
    project_attach.add_argument("--path", type=Path)
    project_attach.add_argument("--repo", help="GitHub repository in owner/name form")
    project_attach.add_argument("--remote", help="Git remote for a hybrid attachment (defaults to origin)")
    project_commands.add_parser("list", help="list saved attachments")
    project_show = project_commands.add_parser("show", help="show a saved attachment")
    project_show.add_argument("project_id")
    project_github = project_commands.add_parser("github", help="read GitHub metadata without cloning")
    project_github.add_argument("project_id")
    project_github.add_argument(
        "--section", choices=("repository", "issues", "pulls", "branches", "commits", "actions", "releases"),
        default="repository",
    )
    project_github.add_argument("--limit", type=int, default=20, help="maximum remote rows to request, from 1 to 20")
    project_git = project_commands.add_parser("git", help="inspect, compare and merge registered Git projects")
    project_git.set_defaults(project_git_action=None)
    project_git_commands = project_git.add_subparsers(dest="project_git_action", required=True)
    project_git_inspect = project_git_commands.add_parser("inspect", help="bounded read-only Git facts")
    project_git_inspect.add_argument("workspace_id")
    project_git_branches = project_git_commands.add_parser("branches", help="list local and remote branches")
    project_git_branches.add_argument("workspace_id")
    project_git_history = project_git_commands.add_parser("history", help="bounded commit history")
    project_git_history.add_argument("workspace_id")
    project_git_history.add_argument("--limit", type=int, default=20)
    project_git_history.add_argument("--path")
    project_git_remotes = project_git_commands.add_parser("remotes", help="credential-redacted remotes")
    project_git_remotes.add_argument("workspace_id")
    project_git_validate = project_git_commands.add_parser("validate", help="integrity and rollback capability")
    project_git_validate.add_argument("workspace_id")
    project_git_compare = project_git_commands.add_parser("compare", help="compare two registered repositories")
    project_git_compare.add_argument("target_workspace_id")
    project_git_compare.add_argument("source_workspace_id")
    project_git_compare.add_argument("--target-branch", default="HEAD")
    project_git_compare.add_argument("--source-branch", default="HEAD")
    project_git_preview = project_git_commands.add_parser("merge-preview", help="preview a merge and persist a plan")
    project_git_preview.add_argument("target_workspace_id")
    project_git_preview.add_argument("source_workspace_id")
    project_git_preview.add_argument("--target-branch", default="HEAD")
    project_git_preview.add_argument("--source-branch", default="HEAD")
    project_git_preview.add_argument("--destination")
    project_git_preview.add_argument("--strategy", choices=("refuse", "target", "source"), default="refuse")
    project_git_preview.add_argument("--branch")
    project_git_apply = project_git_commands.add_parser("merge-apply", help="apply a previewed merge as one branch")
    project_git_apply.add_argument("plan_id")
    project_git_apply.add_argument("--confirm", action="store_true")
    project_import = project_commands.add_parser("import", help="clone a Git repository into the catalog")
    project_import.add_argument("name")
    project_import.add_argument("source")
    project_import.add_argument("--destination")
    project_import.add_argument("--branch")
    project_import.add_argument("--confirm", action="store_true")
    project_move = project_commands.add_parser("move", help="move a registered project within the catalog")
    project_move.add_argument("workspace_id")
    project_move.add_argument("destination")
    project_move.add_argument("--confirm", action="store_true")


def _add_codebase(commands):
    codebase = commands.add_parser("codebase", help="manage Codebase Memory for an explicit workspace")
    codebase_commands = codebase.add_subparsers(dest="codebase_action", required=True)
    codebase_index = codebase_commands.add_parser("index", help="index a clean Git workspace and record its revision")
    codebase_index.add_argument("workspace_id", help="ID returned by mcp-lab workspace add/list")
    codebase_index.add_argument("--mode", choices=("fast", "moderate", "full"), default="fast")
    codebase_index.add_argument("--coverage-path", action="append", required=True)
    codebase_index.set_defaults(handler="codebase_index")
    codebase_status = codebase_commands.add_parser("status", help="check the receipt and current index freshness")
    codebase_status.add_argument("workspace_id", help="registered workspace ID")
    codebase_status.add_argument("--coverage-path", action="append", default=[])
    codebase_status.add_argument("--require-fresh", action="store_true")
    codebase_status.set_defaults(handler="codebase_status")


def _add_openspec(commands):
    openspec = commands.add_parser(
        "openspec",
        help="inspect, validate and explicitly archive changes in a registered OpenSpec workspace",
    )
    openspec_commands = openspec.add_subparsers(dest="openspec_action", required=True)
    openspec_list = openspec_commands.add_parser("list", help="list changes or specs as JSON")
    openspec_list.add_argument("--workspace-id", required=True, help="ID returned by mcp-lab workspace add/list")
    openspec_list.add_argument("--specs", action="store_true")
    openspec_list.add_argument("--sort", choices=("recent", "name"), default="recent")
    openspec_list.set_defaults(handler="openspec_list")
    openspec_show = openspec_commands.add_parser("show", help="show one change or spec as JSON")
    openspec_show.add_argument("item")
    openspec_show.add_argument("--workspace-id", required=True, help="ID returned by mcp-lab workspace add/list")
    openspec_show.add_argument("--type", choices=("change", "spec"))
    openspec_show.set_defaults(handler="openspec_show")
    openspec_validate = openspec_commands.add_parser("validate", help="strictly validate one change or spec")
    openspec_validate.add_argument("item")
    openspec_validate.add_argument("--workspace-id", required=True, help="ID returned by mcp-lab workspace add/list")
    openspec_validate.set_defaults(handler="openspec_validate")
    openspec_archive = openspec_commands.add_parser(
        "archive",
        help="archive a completed change after reviewing the registered workspace; requires --confirm",
    )
    openspec_archive.add_argument("change")
    openspec_archive.add_argument("--workspace-id", required=True, help="ID returned by mcp-lab workspace add/list")
    openspec_archive.add_argument("--confirm", action="store_true")
    openspec_archive.set_defaults(handler="openspec_archive")


def _add_workflow(commands):
    workflow = commands.add_parser("workflow", help="verify a local development change")
    workflow_commands = workflow.add_subparsers(dest="workflow_action", required=True)
    workflow_start = workflow_commands.add_parser("start", help="record a request and its Git base")
    workflow_root = workflow_start.add_mutually_exclusive_group(required=True)
    workflow_root.add_argument("--workspace-id")
    workflow_root.add_argument("--project-id", help="local or hybrid project ID")
    workflow_request = workflow_start.add_mutually_exclusive_group(required=True)
    workflow_request.add_argument("--request")
    workflow_request.add_argument("--from-beads", action="store_true", help="use the title and description of a ready Beads task")
    workflow_request.add_argument("--next-beads", action="store_true", help="select the highest-priority ready Beads task without a run")
    initial_candidate = workflow_start.add_mutually_exclusive_group()
    initial_candidate.add_argument("--patch", type=Path)
    initial_candidate.add_argument("--executor", help="absolute executable that emits a Git patch")
    workflow_start.add_argument("--worker-image", help="prebuilt local Docker image for isolated execution")
    workflow_start.add_argument("--queue", action="store_true", help="persist the candidate for workflow worker")
    workflow_start.add_argument("--request-key", help="reuse an earlier queued submission in this workspace")
    workflow_start.add_argument("--beads-task", help="existing Beads task ID for queued execution")
    workflow_start.add_argument("--spec-change", help="OpenSpec change associated with the run")
    workflow_start.add_argument("--resource-memory-mb", type=int, help="individual worker memory limit for this run in MiB; default is the shared budget")
    workflow_start.add_argument("--resource-cpus", type=float, help="individual worker CPU limit for this run; default is the shared budget")
    workflow_start.add_argument("--resource-timeout-seconds", type=int, help="individual worker timeout for this run in seconds; default is the shared budget")
    workflow_start.add_argument("--check", nargs=argparse.REMAINDER, required=True, help="absolute executable followed by arguments; place last")
    workflow_start.set_defaults(handler="workflow_start")
    workflow_status = workflow_commands.add_parser("status", help="inspect a saved run and its evidence")
    workflow_status.add_argument("run_id")
    workflow_status.set_defaults(handler="workflow_status")
    workflow_list = workflow_commands.add_parser("list", help="list recent persisted workflow runs")
    workflow_list.add_argument("--limit", type=int, default=20)
    workflow_list.set_defaults(handler="workflow_list")
    workflow_task = workflow_commands.add_parser("task", help="show a Beads task and its queued run")
    workflow_task.add_argument("task_id")
    task_scope = workflow_task.add_mutually_exclusive_group(required=True)
    task_scope.add_argument("--project-id")
    task_scope.add_argument("--workspace-id")
    workflow_task.set_defaults(handler="workflow_task")
    workflow_complete = workflow_commands.add_parser("complete-task", help="record a reviewed workflow outcome in Beads")
    workflow_complete.add_argument("run_id")
    workflow_complete.set_defaults(handler="workflow_complete")
    workflow_resume = workflow_commands.add_parser("resume", help="apply and verify a local candidate")
    workflow_resume.add_argument("run_id")
    candidate = workflow_resume.add_mutually_exclusive_group()
    candidate.add_argument("--patch", type=Path)
    candidate.add_argument("--executor", help="absolute executable that emits a Git patch")
    workflow_resume.set_defaults(handler="workflow_resume")
    workflow_cancel = workflow_commands.add_parser("cancel", help="cancel a waiting workflow run")
    workflow_cancel.add_argument("run_id")
    workflow_cancel.set_defaults(handler="workflow_cancel")
    workflow_retry = workflow_commands.add_parser("retry", help="queue a failed Docker run using its saved inputs")
    workflow_retry.add_argument("run_id")
    workflow_retry.set_defaults(handler="workflow_retry")
    workflow_worker = workflow_commands.add_parser("worker", help="consume and recover queued Docker runs")
    workflow_worker.add_argument("--once", action="store_true", help="scan the queue once and exit")
    workflow_worker.add_argument("--pull-beads", metavar="PROJECT_ID", help="pull a ready Beads task when the queue is idle")
    workflow_worker.add_argument("--worker-image", help="prebuilt image used for pulled tasks")
    workflow_worker.add_argument("--executor", help="absolute executable inside the worker image")
    workflow_worker.add_argument("--check", nargs=argparse.REMAINDER, help="verification command for pulled tasks; place last")
    workflow_worker.add_argument("--jobs", type=int, default=0, help="desired maximum parallel local Docker slots: 0 = automatic resource-derived; a positive value is still bounded by admission control")
    workflow_worker.set_defaults(handler="workflow_worker")
    workflow_review = workflow_commands.add_parser("review", help="review a verified candidate in a fresh checkout")
    workflow_review.add_argument("run_id")
    workflow_review.add_argument("--reviewer", required=True, help="absolute executable that emits a JSON verdict")
    workflow_review.set_defaults(handler="workflow_review")
    workflow_publish = workflow_commands.add_parser("publish", help="push an approved candidate and create a draft GitHub PR")
    workflow_publish.add_argument("run_id")
    workflow_publish.add_argument("--repo", required=True, help="GitHub repository in owner/name form")
    workflow_publish.add_argument("--base", required=True, help="target GitHub branch")
    workflow_publish.add_argument("--confirm", action="store_true")
    workflow_publish.add_argument("--expected-tree", help="exact tree from the approved delivery preview")
    workflow_publish.set_defaults(handler="workflow_publish")
    workflow_reconcile = workflow_commands.add_parser("reconcile", help="find a draft PR for a recorded publication without writing to GitHub")
    workflow_reconcile.add_argument("run_id")
    workflow_reconcile.set_defaults(handler="workflow_reconcile")
    workflow_ci = workflow_commands.add_parser("ci", help="read check runs for the exact published PR head")
    workflow_ci.add_argument("run_id")
    workflow_ci.add_argument("--require-check", action="append", default=[], metavar="NAME")
    workflow_ci.set_defaults(handler="workflow_ci")


def _add_server_and_broker(commands):
    server = commands.add_parser("server", help="run the MCP server")
    server_commands = server.add_subparsers(dest="server_action", required=True)
    server_run = server_commands.add_parser("run", help="run the canonical MCP server over stdio")
    server_profile = server_run.add_mutually_exclusive_group()
    server_profile.add_argument("--read-only", action="store_true", help="keep state-changing tools denied while preserving the shared catalog")
    server_profile.add_argument("--project-management", action="store_true",
                                help="allow catalog-scoped project attachment while keeping other writes denied")
    server_run.set_defaults(handler="server_run")
    broker = commands.add_parser("broker", help="run the Host Execution Broker service")
    broker_commands = broker.add_subparsers(dest="broker_action", required=True)
    broker_run = broker_commands.add_parser("run", help="run the broker on a Unix Domain Socket")
    broker_run.add_argument("--socket", required=True, help="Unix Domain Socket path to listen on")
    broker_run.add_argument("--execution-root", required=True, help="directory that worker paths are confined to")
    broker_run.add_argument(
        "--workspace-root", type=Path,
        default=Path(os.environ["MCP_LAB_PROJECTS_ROOT"]) if os.environ.get("MCP_LAB_PROJECTS_ROOT") else None,
        help="registered project catalog root for the explicit local Git publication operation",
    )
    broker_run.add_argument("--data-dir", required=True, help="directory for the broker's SQLite intents and audit trail")
    broker_run.add_argument("--docker-endpoint", default="unix:///var/run/docker.sock", help="Docker endpoint the broker drives")
    broker_run.add_argument("--image", action="append", default=[], help="allowlisted worker image (repeatable)")
    broker_run.add_argument("--allow-peer-uid", action="append", default=[], type=int, help="allowed client uid (repeatable; default: any peer that can reach the socket)")
    broker_run.add_argument("--max-connections", type=int, default=0, help="optional IPC limit; 0 derives it from the PID budget")
    broker_run.add_argument("--max-concurrent-workers", default=0, type=int, help="legacy optional Worker count limit; 0 = resource-only")
    broker_run.add_argument("--max-total-cpus", default=0, type=float, help="aggregate CPU budget; 0 = auto")
    broker_run.add_argument("--max-total-memory-mib", default=0, type=int, help="aggregate memory MiB budget; 0 = auto")
    broker_run.add_argument("--max-total-pids", default=0, type=int, help="aggregate PIDs budget; 0 = auto")
    broker_run.add_argument(
        "--rootless-worker-user", default="0:0",
        help="UID:GID for workers under a rootless daemon (default 0:0 for the host Broker adapter)",
    )
    broker_run.add_argument(
        "--rootless-worker-group-add", action="append", type=int, default=[],
        help="supplementary GID added to rootless Workers (repeatable)",
    )
    broker_run.add_argument(
        "--staging-gid", type=int, default=None,
        help="GID shared with the rootless Docker daemon for read-only bind-source traversal",
    )
    broker_run.set_defaults(handler="broker_run")


def _add_deploy(commands):
    deploy_install = commands.add_parser("install", help="install or repair the standalone Compose deployment")
    deploy_install.add_argument("--skip-build", action="store_true", help="reuse the existing image instead of rebuilding")
    deploy_install.set_defaults(handler="deploy_install")
    deploy_start = commands.add_parser("start", help="start the Compose deployment and wait for readiness")
    deploy_start.set_defaults(handler="deploy_start")
    deploy_stop = commands.add_parser("stop", help="stop the Compose deployment")
    deploy_stop.set_defaults(handler="deploy_stop")
    deploy_restart = commands.add_parser("restart", help="restart the Compose deployment and wait for readiness")
    deploy_restart.set_defaults(handler="deploy_restart")
    deploy_update = commands.add_parser("update", help="run the confirmed Compose update with rollback")
    deploy_update.add_argument("--include-broker", action="store_true", help="also update the host Broker source")
    deploy_update.add_argument("--expected-head", help="require the exact full Git commit SHA and a clean checkout")
    deploy_update.set_defaults(handler="deploy_update")
    deploy_logs = commands.add_parser("logs", help="show Compose deployment logs")
    deploy_logs.add_argument("--service", help="limit to one service (mcp or broker)")
    deploy_logs.add_argument("--tail", type=int, default=200, help="number of recent lines (default 200)")
    deploy_logs.add_argument("-f", "--follow", action="store_true", help="follow log output")
    deploy_logs.set_defaults(handler="deploy_logs")
    deploy_uninstall = commands.add_parser("uninstall", help="remove the Compose deployment")
    deploy_uninstall.add_argument("--purge", action="store_true", help="also remove the host state root")
    deploy_uninstall.add_argument("--confirm", action="store_true", help="required with --purge")
    deploy_uninstall.set_defaults(handler="deploy_uninstall")


def main(argv: Sequence[str] | None = None) -> int:
    # The launcher probes every command with exactly --version. A nested
    # --version still belongs to the selected command, e.g. components install.
    argv = sys.argv[1:] if argv is None else list(argv)
    args = _parser(version_only=argv == ["--version"]).parse_args(argv)

    from dataclasses import asdict

    configured_root = args.root or (
        Path(os.environ["MCP_LAB_ROOT"]) if os.environ.get("MCP_LAB_ROOT") else None
    )
    project_root = (configured_root.expanduser() if configured_root else Path.cwd()).resolve()
    if configured_root:
        os.environ["MCP_LAB_ROOT"] = str(project_root)

    manifest_path = None
    uses_beads = args.handler == "workflow_task" or any(
        getattr(args, flag, None) for flag in ("from_beads", "next_beads", "pull_beads")
    )
    if args.command in {"components", "bootstrap", "openspec"} or uses_beads:
        checkout_manifest = project_root / "versions" / "components.lock.json"
        if checkout_manifest.is_file():
            manifest_path = checkout_manifest
    if args.handler in {"components_install", "components_activate", "components_rollback", "bootstrap"} and configured_root is None and manifest_path is None:
        print(
            "mcp-lab: component installation requires an MCP Lab checkout or an explicit --root",
            file=sys.stderr,
        )
        return 2

    try:
        if args.handler == "backup":
            from mcp_lab import deploy
            delegate = _require_delegation(project_root)
            if args.backup_action == "list":
                if delegate:
                    return _emit_native_result(deploy.delegate_state_command(project_root, ["backup", "list"], timeout=120))
                from mcp_lab.backup import list_backups
                _print_json(list_backups())
                return 0
            if args.backup_action == "verify":
                reference = str(args.path) if args.path is not None else None
                if delegate:
                    arguments = ["backup", "verify"] + ([reference] if reference else [])
                    return _emit_native_result(deploy.delegate_state_command(project_root, arguments, timeout=300))
                from mcp_lab.backup import verify_backup, verify_latest_backup
                _print_json(verify_backup(reference) if reference else verify_latest_backup())
                return 0
            if args.backup_action == "create":
                managed = None
                export = None
                if args.sync_beads:
                    if not args.beads_quiesced:
                        raise ValueError("stop independent Beads writers and pass --beads-quiesced")
                    workspace_id, directory = args.sync_beads
                    managed = (project_root, workspace_id, Path(directory))
                if args.beads_all is not None:
                    if not args.beads_quiesced:
                        raise ValueError("stop independent Beads writers and pass --beads-quiesced")
                    export = (project_root, args.beads_all)
                if delegate:
                    arguments = ["backup", "create"]
                    if args.path is not None:
                        arguments.append(str(args.path))
                    if args.beads_backup is not None:
                        arguments += ["--beads-backup", str(args.beads_backup)]
                    if managed is not None:
                        arguments += ["--sync-beads", managed[1], str(managed[2])]
                    if export is not None:
                        arguments += ["--beads-all", str(export[1])]
                    if args.beads_quiesced:
                        arguments.append("--beads-quiesced")
                    return _emit_native_result(deploy.delegate_state_command(project_root, arguments, timeout=900))
                from mcp_lab.backup import create_backup
                path = create_backup(
                    args.path, beads_backup=args.beads_backup, managed_beads=managed, beads_export=export,
                )
                _print_json({"id": path.name, "path": str(path)})
                return 0
            if args.backup_action == "restore-beads":
                if not args.beads_quiesced:
                    raise ValueError("stop independent Beads writers and pass --beads-quiesced to confirm replacement")
                if delegate:
                    arguments = ["backup", "restore-beads", str(args.path), "--workspace-id", args.workspace_id, "--beads-quiesced"]
                    return _emit_native_result(deploy.delegate_state_command(project_root, arguments, timeout=600))
                from mcp_lab.backup import restore_beads
                restore_beads(args.path, project_root=project_root, workspace_id=args.workspace_id)
                _print_json({"workspace_id": args.workspace_id, "restored": True})
                print(
                    "mcp-lab: Beads may point at the temporary restore copy. Reconfigure the private "
                    "backup destination with the pinned bd backup init before backing up again; see BACKUP_RESTORE.md.",
                    file=sys.stderr,
                )
                return 0
            reference = str(args.path)
            if delegate:
                return _restore_delegated(project_root, reference)
            from mcp_lab.backup import restore_backup
            _print_json({"id": Path(reference).name, "path": str(restore_backup(reference))})
            return 0
        if args.handler == "restore":
            from mcp_lab import deploy
            reference = args.backup
            if _require_delegation(project_root):
                return _restore_delegated(project_root, reference)
            from mcp_lab.backup import restore_backup
            _print_json({"id": Path(reference).name, "path": str(restore_backup(reference))})
            return 0
        if args.command == "project":
            from mcp_lab.projects import attach_project, get_project, inspect_github_project, list_projects

            if args.project_action == "import":
                from mcp_lab.project_git import import_repository

                result = import_repository(
                    args.name, args.source, destination=args.destination,
                    branch=args.branch, confirm=args.confirm,
                )
                _print_json(result)
                return 0
            if args.project_action == "move":
                from mcp_lab.project_git import move_project

                result = move_project(args.workspace_id, args.destination, confirm=args.confirm)
                _print_json(result)
                return 0
            if args.project_action == "git":
                from mcp_lab import project_git

                action = args.project_git_action
                if action == "inspect":
                    result = project_git.inspect_source(args.workspace_id)
                elif action == "branches":
                    result = project_git.list_branches(args.workspace_id)
                elif action == "history":
                    result = project_git.list_history(args.workspace_id, limit=args.limit, path=args.path)
                elif action == "remotes":
                    result = project_git.list_remotes(args.workspace_id)
                elif action == "validate":
                    result = project_git.validate_repository(args.workspace_id)
                elif action == "compare":
                    result = project_git.compare_repositories(
                        args.target_workspace_id, args.source_workspace_id,
                        target_branch=args.target_branch, source_branch=args.source_branch,
                    )
                elif action == "merge-preview":
                    result = project_git.merge_preview(
                        args.target_workspace_id, args.source_workspace_id,
                        target_branch=args.target_branch, source_branch=args.source_branch,
                        destination=args.destination, strategy=args.strategy, branch=args.branch,
                    )
                else:
                    result = project_git.merge_apply(args.plan_id, confirmed=args.confirm)
                _print_json(result)
                return 0

            if args.project_action == "attach":
                result = asdict(attach_project(args.name, path=args.path, repository=args.repo, remote=args.remote))
            elif args.project_action == "list":
                result = [asdict(project) for project in list_projects()]
            elif args.project_action == "show":
                result = asdict(get_project(args.project_id))
            else:
                result = inspect_github_project(args.project_id, args.section, limit=args.limit)
            _print_json(result)
            return 0
        if args.command == "workflow":
            from mcp_lab.orchestrator import (
                cancel_run, enqueue_next_beads, get_run, resume_run, retry_run, review_run, start_run, work_queue,
            )

            if args.handler == "workflow_task":
                from mcp_lab.beads import inspect_task

                workspace_id = args.workspace_id
                if args.project_id is not None:
                    from mcp_lab.projects import resolve_local_project

                    workspace_id = resolve_local_project(args.project_id).workspace_id
                _print_json(inspect_task(project_root, workspace_id, args.task_id, manifest_path=manifest_path))
                return 0
            if args.handler == "workflow_list":
                from mcp_lab.run_store import recent_runs

                if not 1 <= args.limit <= 100:
                    raise ValueError("--limit must be between 1 and 100")
                _print_json(recent_runs(args.limit))
                return 0
            if args.handler == "workflow_start":
                workspace_id = args.workspace_id
                if args.project_id is not None:
                    from mcp_lab.projects import resolve_local_project

                    workspace_id = resolve_local_project(args.project_id).workspace_id
                resource_budgets = {
                    "resource_memory_bytes": (
                        args.resource_memory_mb * 1024**2
                        if args.resource_memory_mb is not None else None
                    ),
                    "resource_cpus": args.resource_cpus,
                    "resource_timeout_seconds": args.resource_timeout_seconds,
                }
                request = args.request
                if args.from_beads:
                    from mcp_lab.beads import ready_request

                    if not args.queue or args.beads_task is None:
                        raise ValueError("--from-beads requires --queue and --beads-task")
                    request = ready_request(project_root, workspace_id, args.beads_task, manifest_path=manifest_path)
                if args.next_beads:
                    if not args.queue or not args.worker_image or not args.executor:
                        raise ValueError("--next-beads requires --queue, --worker-image and --executor")
                    if args.beads_task is not None or args.request_key is not None:
                        raise ValueError("--next-beads selects the Beads task and request key")
                    selected = enqueue_next_beads(
                        project_root, workspace_id, args.check, project_id=args.project_id,
                        worker_image=args.worker_image, executor=args.executor,
                        spec_change=args.spec_change, manifest_path=manifest_path, **resource_budgets,
                    )
                    _print_json(selected if selected is not None else {"status": "idle"})
                    return 0
                run = start_run(
                    workspace_id, request, args.check, project_id=args.project_id,
                    worker_image=args.worker_image, queue=args.queue, patch=args.patch,
                    executor=args.executor, request_key=args.request_key,
                    beads_task=args.beads_task, spec_change=args.spec_change,
                    beads_root=project_root if args.from_beads else None,
                    beads_manifest=manifest_path, **resource_budgets,
                )
                if not args.queue and (args.patch is not None or args.executor is not None):
                    run = resume_run(run["id"], args.patch, args.executor)
            elif args.handler == "workflow_worker":
                if args.pull_beads is None:
                    if args.worker_image or args.executor or args.check is not None:
                        raise ValueError("worker intake options require --pull-beads")
                    return work_queue(once=args.once, jobs=args.jobs)
                if not args.worker_image or not args.executor or not args.check:
                    raise ValueError("--pull-beads requires --worker-image, --executor and --check")
                from functools import partial
                from mcp_lab.projects import resolve_local_project

                project = resolve_local_project(args.pull_beads)
                admit = partial(
                    enqueue_next_beads, project_root, project.workspace_id, args.check,
                    project_id=project.id, worker_image=args.worker_image, executor=args.executor,
                    manifest_path=manifest_path,
                )
                return work_queue(once=args.once, admit=admit, jobs=args.jobs)
            elif args.handler == "workflow_complete":
                from mcp_lab.beads import complete_run

                run = complete_run(args.run_id)
            elif args.handler == "workflow_resume":
                run = resume_run(args.run_id, args.patch, args.executor)
            elif args.handler == "workflow_cancel":
                run = cancel_run(args.run_id)
            elif args.handler == "workflow_retry":
                run = retry_run(args.run_id)
            elif args.handler == "workflow_review":
                run = review_run(args.run_id, args.reviewer)
                _print_json(run)
                return 0 if run["review"]["decision"] == "approved" else 1
            elif args.handler == "workflow_publish":
                from mcp_lab.delivery import publish_run

                run = publish_run(args.run_id, args.repo, args.base, args.confirm, expected_tree=args.expected_tree)
            elif args.handler == "workflow_reconcile":
                from mcp_lab.delivery import reconcile_run

                run = reconcile_run(args.run_id)
                _print_json(run)
                return 0 if run["delivery"].get("pull_request") else 1
            elif args.handler == "workflow_ci":
                from mcp_lab.ci import inspect_run_ci

                evidence = inspect_run_ci(args.run_id, args.require_check)
                _print_json(evidence)
                return 0 if evidence["status"] in {"observed", "success"} else 1
            else:
                run = get_run(args.run_id)
            _print_json(run)
            return 1 if args.handler != "workflow_status" and run["status"] == "failed" else 0
        def _doctor(args):
            from mcp_lab.diagnostics import doctor_report

            _print_json(doctor_report(project_root))
            return 0

        def _infra_status(args):
            from mcp_lab.infrastructure import host_network_snapshot

            _print_json(host_network_snapshot())
            return 0

        def _infra_docker(args):
            from mcp_lab.infrastructure import docker_inventory

            result = docker_inventory()
            _print_json(result)
            return 0 if result["status"] == "available" else 1

        def _infra_targets(args):
            from mcp_lab.infrastructure_state import list_targets

            _print_json([asdict(item) for item in list_targets(include_disabled=args.include_disabled)])
            return 0

        def _infra_register(args):
            from mcp_lab.infrastructure_operations import operation_definition
            from mcp_lab.infrastructure_state import register_target

            if any(operation_definition(item).risk != "read-only" for item in args.operation):
                raise ValueError("diagnostic target registration accepts read-only operations")
            target = register_target(
                args.name, args.provider, args.endpoint, host_key_sha256=args.host_key_sha256,
                credential_ref=args.credential_ref, allowed_operations=args.operation,
            )
            _print_json(asdict(target))
            return 0

        def _infra_policy(args):
            from mcp_lab.infrastructure_control import evaluate_operation

            decision = evaluate_operation(
                args.target_id, args.operation_id, _parse_json_arguments(args.arguments)
            )
            _print_json(asdict(decision))
            return 0 if decision.allowed else 1

        def _infra_plan(args):
            from mcp_lab.infrastructure_control import prepare_operation

            plan = prepare_operation(
                args.target_id, args.operation_id, _parse_json_arguments(args.arguments),
                args.key, channel="cli", ttl_seconds=args.ttl,
            )
            _print_json(asdict(plan))
            return 0

        def _infra_confirm(args):
            from mcp_lab.infrastructure_control import confirm_operation_plan

            _print_json(asdict(confirm_operation_plan(args.plan_id, args.token, channel="cli")))
            return 0

        def _infra_recover(args):
            from mcp_lab.infrastructure_control import record_plan_recovery

            _print_json(asdict(record_plan_recovery(args.plan_id, _parse_json_arguments(args.recovery), channel="cli")))
            return 0

        def _infra_execute(args):
            from mcp_lab.infrastructure_control import execute_operation_plan

            result = execute_operation_plan(args.plan_id, channel="cli")
            _print_json(asdict(result))
            return 0 if result.status == "completed" else 1

        def _infra_reconcile(args):
            from mcp_lab.infrastructure_control import reconcile_interrupted_runs

            _print_json([asdict(record) for record in reconcile_interrupted_runs(channel="cli")])
            return 0

        def _components_list(args):
            from mcp_lab.artifacts import component_inventory

            _print_json(component_inventory(project_root, manifest_path=manifest_path))
            return 0

        def _components_install(args):
            from mcp_lab.artifacts import install_component

            binary = install_component(project_root, args.component, manifest_path=manifest_path, version=args.version)
            print(f"Installed candidate: {args.component} -> {binary}")
            print("The candidate is not activated or qualified by installation alone.")
            return 0

        def _components_health(args):
            from mcp_lab.artifacts import component_health

            component_ids = (args.component,) if args.component else _BOOTSTRAP_COMPONENTS
            results = [
                component_health(project_root, component_id, manifest_path=manifest_path)
                for component_id in component_ids
            ]
            _print_json(results)
            return 0 if all(result["status"] == "healthy" for result in results) else 1

        def _components_activate(args):
            from mcp_lab.artifacts import activate_component

            result = activate_component(
                project_root, args.component, args.version, confirm=args.confirm, manifest_path=manifest_path
            )
            _print_json(result)
            return 0

        def _components_rollback(args):
            from mcp_lab.artifacts import rollback_component

            result = rollback_component(
                project_root, args.component, confirm=args.confirm, manifest_path=manifest_path
            )
            _print_json(result)
            return 0

        def _bootstrap(args):
            from mcp_lab.artifacts import install_component

            installed = []
            for component_id in _BOOTSTRAP_COMPONENTS:
                binary = install_component(project_root, component_id, manifest_path=manifest_path)
                installed.append({"component": component_id, "binary": str(binary)})
                print(f"Installed candidate: {component_id} -> {binary}")
            print("Superpowers remains agent-side and is not installed as a daemon.")
            _print_json({"profile": args.profile, "installed": installed})
            print("Installation does not imply native qualification or activation.")
            return 0

        def _documents_collections(args):
            from mcp_lab.documents import list_collections

            _print_json(list_collections())
            return 0

        def _documents_list(args):
            from mcp_lab.documents import list_documents

            _print_json(list_documents(args.collection_id, args.path))
            return 0

        def _documents_read(args):
            from mcp_lab.documents import read_document

            sys.stdout.write(read_document(args.collection_id, args.path)["content"])
            return 0

        def _workspace_list(args):
            from mcp_lab.state import list_workspaces

            _print_json([asdict(item) for item in list_workspaces()])
            return 0

        def _workspace_add(args):
            from mcp_lab.state import register_workspace

            _print_json(asdict(register_workspace(args.name, args.path)))
            return 0

        def _workspace_repair(args):
            from mcp_lab.project_git import repair_preview, repair_workspace

            if args.confirm_preview is None:
                _print_json(repair_preview(args.workspace_id, args.destination))
            else:
                _print_json(repair_workspace(
                    args.workspace_id, args.destination, args.confirm_preview,
                    confirm=True, allow_unverified=args.allow_unverified,
                ))
            return 0

        def _workspace_store_migrate(args):
            from mcp_lab import deploy
            from mcp_lab.store_migration import migrate, preview

            arguments = ["workspace", "store-migrate", args.workspace_id]
            if args.confirm_preview is not None:
                arguments += ["--confirm-preview", args.confirm_preview]
            if _require_delegation(project_root):
                timeout = 120 if args.confirm_preview is None else 600
                return _emit_native_result(deploy.delegate_state_command(project_root, arguments, timeout=timeout))
            if args.confirm_preview is None:
                _print_json(preview(args.workspace_id))
            else:
                _print_json(migrate(args.workspace_id, args.confirm_preview, confirm=True))
            return 0

        def _workspace_store_rollback(args):
            from mcp_lab import deploy
            from mcp_lab.store_migration import rollback

            arguments = ["workspace", "store-rollback", args.workspace_id]
            if args.confirm:
                arguments.append("--confirm")
            if _require_delegation(project_root):
                return _emit_native_result(deploy.delegate_state_command(project_root, arguments, timeout=600))
            _print_json(rollback(args.workspace_id, confirm=args.confirm))
            return 0

        def _workspace_store_status(args):
            from mcp_lab import deploy
            from mcp_lab.store_migration import receipt

            arguments = ["workspace", "store-status", args.workspace_id]
            if _require_delegation(project_root):
                return _emit_native_result(deploy.delegate_state_command(project_root, arguments, timeout=120))
            recorded = receipt(args.workspace_id)
            _print_json(recorded or {"status": "not migrated", "workspace_id": args.workspace_id})
            return 0

        def _workspace_rename(args):
            from mcp_lab.state import rename_workspace

            _print_json(asdict(rename_workspace(args.workspace_id, args.name, args.confirm_name)))
            return 0

        def _workspace_remove(args):
            from mcp_lab.state import (
                WorkspaceDependencyError,
                preview_workspace_unregister,
                unregister_workspace,
            )

            if args.confirm_name is None:
                preview = preview_workspace_unregister(args.workspace_id)
                _print_json(asdict(preview))
                return 0 if preview.found else 2
            try:
                removed = unregister_workspace(args.workspace_id, args.confirm_name)
            except WorkspaceDependencyError as exc:
                _print_json({"removed": False, "error": str(exc), "preview": asdict(exc.preview)})
                return 2
            if removed is None:
                _print_json({"removed": False, "error": "workspace is not registered"})
                return 2
            _print_json({"removed": True, "workspace": asdict(removed)})
            return 0

        def _codebase_index(args):
            from mcp_lab.codebase import index_workspace

            receipt = index_workspace(
                project_root, args.workspace_id, mode=args.mode,
                coverage_paths=tuple(args.coverage_path),
            )
            _print_json({"status": "indexed", "receipt": receipt})
            return 0

        def _codebase_status(args):
            if args.require_fresh and not args.coverage_path:
                print("mcp-lab: --require-fresh needs at least one --coverage-path", file=sys.stderr)
                return 2
            from mcp_lab.codebase import index_status

            result = index_status(
                project_root, args.workspace_id, coverage_paths=tuple(args.coverage_path),
            )
            _print_json(result)
            if args.require_fresh and not result["fresh"]:
                return 2
            return 0

        def _openspec_list(args):
            from mcp_lab.openspec import list_items

            result = list_items(
                project_root, args.workspace_id, specs=args.specs, sort=args.sort,
                manifest_path=manifest_path,
            )
            return _emit_native_result(result)

        def _openspec_show(args):
            from mcp_lab.openspec import show_item

            result = show_item(
                project_root, args.workspace_id, args.item, item_type=args.type,
                manifest_path=manifest_path,
            )
            return _emit_native_result(result)

        def _openspec_validate(args):
            from mcp_lab.openspec import validate_item

            result = validate_item(
                project_root, args.workspace_id, args.item, manifest_path=manifest_path,
            )
            return _emit_native_result(result)

        def _openspec_archive(args):
            if not args.confirm:
                print(
                    "mcp-lab: OpenSpec archive merges delta specs and moves the change; "
                    "review the registered workspace and pass --confirm",
                    file=sys.stderr,
                )
                return 2
            from mcp_lab.openspec import archive_change

            result = archive_change(
                project_root, args.workspace_id, args.change, confirmed=True,
                manifest_path=manifest_path,
            )
            return _emit_native_result(result)

        def _status(args):
            from mcp_lab.status import active_deployment_env, host_status_snapshot, lab_status_snapshot

            env = active_deployment_env(project_root)
            if env is not None:
                snapshot = host_status_snapshot(project_root, env=env)
                _print_json(snapshot)
                return 0 if snapshot.get("core", {}).get("status") == "healthy" else 1
            snapshot = lab_status_snapshot()
            _print_json(snapshot)
            return 0 if snapshot["state_status"] == "ready" else 1

        _HANDLERS = {
            "status": _status,
            "doctor": _doctor,
            "infra_status": _infra_status,
            "infra_docker": _infra_docker,
            "infra_targets": _infra_targets,
            "infra_register": _infra_register,
            "infra_policy": _infra_policy,
            "infra_plan": _infra_plan,
            "infra_confirm": _infra_confirm,
            "infra_recover": _infra_recover,
            "infra_execute": _infra_execute,
            "infra_reconcile": _infra_reconcile,
            "components_list": _components_list,
            "components_install": _components_install,
            "components_health": _components_health,
            "components_activate": _components_activate,
            "components_rollback": _components_rollback,
            "bootstrap": _bootstrap,
            "documents_collections": _documents_collections,
            "documents_list": _documents_list,
            "documents_read": _documents_read,
            "workspace_list": _workspace_list,
            "workspace_add": _workspace_add,
            "workspace_repair": _workspace_repair,
            "workspace_store_migrate": _workspace_store_migrate,
            "workspace_store_rollback": _workspace_store_rollback,
            "workspace_store_status": _workspace_store_status,
            "workspace_rename": _workspace_rename,
            "workspace_remove": _workspace_remove,
            "codebase_index": _codebase_index,
            "codebase_status": _codebase_status,
            "openspec_list": _openspec_list,
            "openspec_show": _openspec_show,
            "openspec_validate": _openspec_validate,
            "openspec_archive": _openspec_archive,
        }
        handler = _HANDLERS.get(args.handler)
        if handler is not None:
            return handler(args)
        if args.handler in {
            "deploy_install", "deploy_start", "deploy_stop", "deploy_restart",
            "deploy_update", "deploy_logs", "deploy_uninstall",
        }:
            from mcp_lab import deploy

            if args.handler == "deploy_install":
                result = deploy.install(project_root, skip_build=args.skip_build)
                _print_json(result)
                print(
                    "mcp-lab: deployment ready.\n"
                    "  MCP client stdio: docker compose exec -T mcp mcp-lab server run\n"
                    "  ChatGPT tunnel:   bind the official tunnel-client to that command\n"
                    "  Operator CLI:     ./mcp-lab status | doctor | logs | backup create <path>",
                    flush=True,
                )
                return 0
            if args.handler == "deploy_start":
                deploy.start(project_root)
                _print_json({"status": "started"})
                return 0
            if args.handler == "deploy_stop":
                deploy.stop(project_root)
                _print_json({"status": "stopped"})
                return 0
            if args.handler == "deploy_restart":
                deploy.restart(project_root)
                _print_json({"status": "restarted"})
                return 0
            if args.handler == "deploy_update":
                deploy.update(project_root, include_broker=args.include_broker, expected_head=args.expected_head)
                _print_json({"status": "updated"})
                return 0
            if args.handler == "deploy_logs":
                deploy.logs(project_root, args.service, args.tail, args.follow)
                return 0
            deploy.uninstall(project_root, purge=args.purge, confirmed=args.confirm)
            _print_json({"status": "uninstalled", "purged": args.purge})
            return 0
        if args.handler == "broker_run":
            import signal
            import threading

            from mcp_lab.broker import BrokerConfig, BrokerServer, BrokerService, configured_worker_images
            from mcp_lab.language_workers import language_images

            budgets = {
                "max_concurrent_workers": args.max_concurrent_workers,
                "max_total_cpus": args.max_total_cpus,
                "max_total_memory_mib": args.max_total_memory_mib,
                "max_total_pids": args.max_total_pids,
            }
            import math
            from mcp_lab.resources import automatic_worker_budgets
            if any(not math.isfinite(value) or value < 0 for value in budgets.values()) or args.max_connections < 0:
                raise SystemExit("broker admission budgets must be finite and nonnegative")
            auto_cpu, auto_memory, auto_pids = automatic_worker_budgets()
            budgets["max_total_cpus"] = budgets["max_total_cpus"] or auto_cpu
            budgets["max_total_memory_mib"] = budgets["max_total_memory_mib"] or auto_memory // (1024**2)
            budgets["max_total_pids"] = budgets["max_total_pids"] or auto_pids
            config = BrokerConfig(
                socket_path=Path(args.socket),
                execution_root=Path(args.execution_root),
                data_dir=Path(args.data_dir),
                workspace_root=args.workspace_root,
                docker_endpoint=args.docker_endpoint,
                image_allowlist=configured_worker_images(
                    [*args.image, *language_images().values()], os.environ.get("MCP_LAB_WORKER_IMAGES_JSON", ""),
                ),
                allowed_peer_uids=tuple(args.allow_peer_uid),
                max_connections=args.max_connections or None,
                live_host_guard=True,
                max_concurrent_workers=budgets["max_concurrent_workers"],
                max_total_cpus=budgets["max_total_cpus"],
                max_total_memory_bytes=budgets["max_total_memory_mib"] * 1024 * 1024,
                max_total_pids=budgets["max_total_pids"],
                rootless_worker_user=args.rootless_worker_user,
                rootless_worker_groups=tuple(args.rootless_worker_group_add),
                staging_gid=args.staging_gid,
            )
            service = BrokerService(config)
            server = BrokerServer(service, config)
            server.start()
            stop = threading.Event()
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, lambda *_: stop.set())
            print(f"mcp-lab: broker listening on {args.socket}", file=sys.stderr)
            stop.wait()
            server.stop()
            service.close()
            return 0
        if args.handler == "server_run":
            from mcp_lab.server import create_server

            create_server(read_only=args.read_only, project_management=args.project_management).run(transport="stdio")
            return 0
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"mcp-lab: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
