from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_lab.server import create_server, lab_status_snapshot
from mcp_lab.state import register_workspace
from tests import HermeticStateMixin

ROOT = Path(__file__).resolve().parents[1]

_INFRA_READ_TOOLS = {"infrastructure_targets", "infrastructure_policy"}
_INFRA_WRITE_TOOLS = {
    "infrastructure_plan",
    "infrastructure_confirm",
    "infrastructure_recovery",
    "infrastructure_execute",
    "infrastructure_reconcile",
}
_BASE_TOOLS = {
    "lab_status",
    "lab_backup",
    "developer_components",
    "documents_collections",
    "documents_list",
    "documents_read",
    "workspace_list",
    "project_list",
    "project_discover",

    "workspace_unregister_preview",
    "host_diagnostics",
    "host_targets",
    "host_add",
    "host_remove",
    "host_terminal",
    "host_sudo", "lab_update_status", "lab_update_preview", "lab_update_apply",
    "lab_update_rollback", "lab_update_history",
    "docker_inventory",
    "codebase_search",
    "codebase_trace",
    "codebase_status",
    "openspec_list",
    "openspec_show",
    "openspec_instructions",
    "openspec_read_artifact",
    "openspec_validate",
    "developer_skills_list",
    "developer_skill_read",
}
# The canonical catalog stays visible in every profile. Read-only calls
# are gated at invocation when they expose source files or publication handoff.
_DEV_READ_TOOLS = {
    "dev_workspace_context",
    "dev_git_status",
    "workspace_metadata_status",
    "dev_read_file",
    "dev_test_profiles",
    "dev_publish_preview",
    "dev_publish_export",
    "dev_tasks",
    "dev_task_search",
    "dev_context",
    "dev_results",
    "dev_queue",
}
_DEV_WRITE_TOOLS = {
    "dev_session_open",
    "dev_claim",
    "dev_handoff",
    "dev_submit_patch",
    "dev_rebase",
    "dev_review",
    "dev_record_publication",
    "dev_publish_local",
    "dev_task_create",
    "dev_task_update",
    "dev_task_complete",
    "dev_task_dependency",
    "openspec_create_change",
    "openspec_write_artifact",
    "openspec_archive",
    "codebase_index",

    "dev_heartbeat",
    "dev_resume",
    "dev_complete",
}
_PROJECT_GIT_TOOLS = {
    "project_git_inspect",
    "project_git_branches",
    "project_git_history",
    "project_git_remotes",
    "project_git_validate",
    "project_git_compare",
    "project_git_merge_preview",
    "project_git_merge_apply",
    "project_import",
    "project_move",
    "workspace_repair_preview",
    "workspace_repair",
}
_WORKSPACE_STORE_TOOLS = {
    "workspace_store_migration_preview",
    "workspace_store_migrate",
    "workspace_migration_rollback",
    "workspace_migration_status",
}
FULL_TOOL_SET = (
    _BASE_TOOLS | _DEV_READ_TOOLS | _DEV_WRITE_TOOLS | _PROJECT_GIT_TOOLS
    | _WORKSPACE_STORE_TOOLS
    | {"workspace_unregister", "workspace_rename", "project_attach"} | _INFRA_READ_TOOLS | _INFRA_WRITE_TOOLS
)


def unwrap_result(result):
    data = result.structured_content or {}
    return data.get("result", data) if isinstance(data, dict) else data



@contextlib.contextmanager
def _clean_root_with_manifest():
    """Create a temporary project root with just the manifest, no pre-existing components."""
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        (root / "versions").mkdir(parents=True)
        (root / "versions" / "components.lock.json").write_text(
            (ROOT / "versions" / "components.lock.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        yield root

class MCPServerTests(HermeticStateMixin, unittest.IsolatedAsyncioTestCase):
    async def test_delivery_destinations_parser_is_bounded_and_cached(self):
        from mcp_lab.server import _parse_delivery_destinations

        _parse_delivery_destinations.cache_clear()
        self.addCleanup(_parse_delivery_destinations.cache_clear)
        raw = json.dumps({"workspace-id": "worker-output"})
        first = _parse_delivery_destinations(raw)
        second = _parse_delivery_destinations(raw)
        self.assertIs(first, second)
        self.assertEqual(_parse_delivery_destinations.cache_info().hits, 1)
        with self.assertRaisesRegex(ValueError, "must be a JSON object"):
            _parse_delivery_destinations("[]")
        with self.assertRaisesRegex(ValueError, "configuration limit"):
            _parse_delivery_destinations(" " * 32769)

    async def test_stale_graph_guidance_excludes_native_error_text(self):
        from mcp_lab.codebase import CodebaseMemoryError
        with patch("mcp_lab.codebase.query_graph", side_effect=CodebaseMemoryError("private diagnostic")):
            async with Client(create_server()) as client:
                for tool, param in (("codebase_search", "query"), ("codebase_trace", "function_name")):
                    response = await client.call_tool(tool, {
                        "workspace_id": "workspace", "coverage_paths": ["source.py"], param: "symbol",
                    })
                    self.assertTrue(response.is_error)
                    self.assertIn("codebase_status", response.content[0].text)
                    self.assertNotIn("private diagnostic", response.content[0].text)

    async def test_repair_tools_require_full_profile_and_show_workspace_label(self):
        with tempfile.TemporaryDirectory() as root:
            ws = register_workspace("Example", Path(root))
            args = {"workspace_id": ws.id, "destination": "replacement"}
            async with Client(create_server()) as client:
                listing = unwrap_result(await client.call_tool("workspace_list", {}))
                self.assertEqual(listing[0]["label"], f"Example [{ws.id[:8]}]")
                with patch("mcp_lab.project_git.repair_preview", return_value={"evidence": "commit"}):
                    result = await client.call_tool("workspace_repair_preview", args)
                    self.assertEqual(unwrap_result(result)["evidence"], "commit")
            for profile in ({"read_only": True}, {"project_management": True}):
                async with Client(create_server(**profile)) as client:
                    for tool, extra in (("workspace_repair_preview", {}),
                                        ("workspace_repair", {"preview_sha256": "0"*64, "confirmed": True})):
                        result = await client.call_tool(tool, {**args, **extra})
                        self.assertTrue(result.is_error)
                        self.assertIn("does not authorize", result.content[0].text)

    async def test_in_process_initialize_list_and_calls(self):
        with tempfile.TemporaryDirectory() as state_dir, tempfile.TemporaryDirectory() as workspace, _clean_root_with_manifest() as root:
            with patch.dict(os.environ, {"MCP_LAB_ROOT": str(root), "MCP_LAB_STATE_DIR": state_dir}, clear=False):
                async with Client(create_server()) as client:
                    listed = await client.list_tools()
                    names = {tool.name for tool in listed.tools}
                    self.assertEqual(
                        names,
                        FULL_TOOL_SET,
                    )

                    status = await client.call_tool("lab_status", {})
                    self.assertIsNotNone(status.structured_content)
                    status_data = unwrap_result(status)
                    self.assertEqual(status_data["access_profile"], "full")
                    self.assertEqual(status_data["core_status"], "ready")
                    self.assertEqual(status_data["state_status"], "ready")
                    self.assertEqual(status_data["mcp_interface_version"], 16)
                    self.assertEqual(status_data["developer_component_count"], 4)
                    # Beads, OpenSpec, Codebase Memory and Superpowers are verified as qualified.
                    self.assertEqual(status_data["qualified_developer_component_count"], 4)
                    self.assertEqual(status_data["registered_workspace_count"], 0)
                    self.assertEqual(status_data["build_git_sha"], "unknown")

                    components = await client.call_tool("developer_components", {})
                    self.assertIsNotNone(components.structured_content)
                    component_data = unwrap_result(components)
                    self.assertEqual(len(component_data), 4)
                    self.assertTrue(all(item["installed"] is False for item in component_data))
                    # Binary components are not installed in the disposable root
                    # (unavailable), while the agent-side Superpowers bundle verifies
                    # by its pinned Git blob SHAs.
                    self.assertTrue(all(
                        item["integrity_verified"] is (item["id"] == "superpowers")
                        for item in component_data
                    ))

                    workspace_data = register_workspace("example", Path(workspace))
                    self.assertEqual(workspace_data.name, "example")
                    self.assertEqual(workspace_data.path, str(Path(workspace).resolve()))

                    workspaces = await client.call_tool("workspace_list", {})
                    self.assertEqual(len(unwrap_result(workspaces)), 1)

                    updated_status = await client.call_tool("lab_status", {})
                    self.assertEqual(unwrap_result(updated_status)["registered_workspace_count"], 1)

                    queue = await client.call_tool("dev_queue", {})
                    queue_data = unwrap_result(queue)
                    self.assertEqual(queue_data["queued"], 0)
                    self.assertEqual(queue_data["running"], 0)
                    self.assertIsInstance(queue_data["worker_capacity"], int)
                    self.assertEqual(queue_data["recent_runs"], [])
                    subprocess.run(["git", "init", "-q", workspace], check=True, timeout=10)
                    subprocess.run(["git", "-C", workspace, "-c", "user.name=Lab", "-c",
                                    "user.email=lab@example.org", "commit", "--allow-empty", "-qm", "base"],
                                   check=True, timeout=10)
                    scoped_queue = await client.call_tool(
                        "dev_queue", {"workspace_id": workspace_data.id, "limit": 1},
                    )
                    scoped_data = unwrap_result(scoped_queue)
                    self.assertEqual(scoped_data["workspace_id"], workspace_data.id)
                    self.assertEqual(scoped_data["candidates"], [])
                    self.assertIsNone(scoped_data["next_cursor"])

    async def test_local_project_attachment_is_idempotent_and_preserves_checkout(self):
        with tempfile.TemporaryDirectory() as state_dir, tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            plain = root / "plain"
            plain.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
            (repo / "data.txt").write_text("unchanged", encoding="utf-8")
            (repo / "nested").mkdir()
            with patch.dict(os.environ, {
                "MCP_LAB_STATE_DIR": state_dir,
                "MCP_LAB_PROJECTS_ROOT": str(root),
            }, clear=False):
                async with Client(create_server()) as client:
                    self.assertEqual(unwrap_result(await client.call_tool("project_list", {})), [])
                    for invalid in (plain, repo / "nested", Path("relative"), root / "missing"):
                        refused = await client.call_tool("project_attach", {"name": "VPN", "path": str(invalid)})
                        self.assertTrue(refused.is_error)
                    self.assertEqual(unwrap_result(await client.call_tool("project_list", {})), [])
                    self.assertEqual(unwrap_result(await client.call_tool("workspace_list", {})), [])
                    args = {"name": "VPN", "path": str(repo)}
                    first = await client.call_tool("project_attach", args)
                    self.assertFalse(first.is_error)
                    attached = unwrap_result(first)
                    self.assertEqual(attached["name"], "VPN")
                    self.assertEqual(attached["mode"], "local")
                    self.assertEqual(attached["path"], str(repo.resolve()))
                    self.assertEqual(unwrap_result(await client.call_tool("project_attach", args)), attached)
                    self.assertEqual(unwrap_result(await client.call_tool("project_list", {})), [attached])
                    workspaces = unwrap_result(await client.call_tool("workspace_list", {}))
                    self.assertEqual(len(workspaces), 1)
                    self.assertEqual(workspaces[0]["id"], attached["workspace_id"])
                    conflict = await client.call_tool("project_attach", {"name": "Other", "path": str(repo)})
                    self.assertTrue(conflict.is_error)
                    self.assertEqual(unwrap_result(await client.call_tool("project_list", {})), [attached])

                async with Client(create_server(read_only=True)) as client:
                    status = unwrap_result(await client.call_tool("lab_status", {}))
                    self.assertEqual(status["access_profile"], "read_only")
                    self.assertEqual(unwrap_result(await client.call_tool("project_list", {})), [attached])
                    self.assertEqual(FULL_TOOL_SET, {tool.name for tool in (await client.list_tools()).tools})
                    self.assertIn("project_attach", FULL_TOOL_SET)
                    self.assertTrue((await client.call_tool("project_attach", args)).is_error)

            self.assertEqual((repo / "data.txt").read_text(encoding="utf-8"), "unchanged")
            self.assertFalse((plain / ".git").exists())

    async def test_project_catalog_discovery_and_scoped_attachment(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            catalog = root / "projects"
            checkout = catalog / "team" / "example"
            hidden = catalog / ".hidden"
            outside = root / "outside"
            for repo in (checkout, hidden, outside):
                repo.mkdir(parents=True)
                subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
            (checkout / "README.md").write_text("workspace read allowed", encoding="utf-8")
            subprocess.run(["git", "-C", str(checkout), "config", "user.name", "MCP Lab Test"], check=True, timeout=10)
            subprocess.run(["git", "-C", str(checkout), "config", "user.email", "test@example.invalid"], check=True, timeout=10)
            subprocess.run(["git", "-C", str(checkout), "add", "README.md"], check=True, timeout=10)
            subprocess.run(["git", "-C", str(checkout), "commit", "-qm", "base"], check=True, timeout=10)
            (catalog / "escape").symlink_to(outside, target_is_directory=True)
            broken = catalog / "broken"
            broken.mkdir()
            (broken / ".git").write_text(f"gitdir: {outside / '.git'}\n")
            with patch.dict(os.environ, {
                "MCP_LAB_PROJECTS_ROOT": str(catalog),
                "MCP_LAB_STATE_DIR": str(root / "state"),
            }):
                async with Client(create_server(project_management=True)) as client:
                    status = unwrap_result(await client.call_tool("lab_status", {}))
                    self.assertEqual(status["access_profile"], "project_management")
                    names = {tool.name for tool in (await client.list_tools()).tools}
                    self.assertEqual(names, FULL_TOOL_SET)
                    results = unwrap_result(await client.call_tool("project_discover", {}))
                    self.assertEqual(results, [{
                        "name": "team/example", "path": str(checkout),
                        "project_id": None, "workspace_id": None,
                    }])
                    for path in (outside, catalog / "escape", hidden, broken):
                        result = await client.call_tool("project_attach", {"name": "invalid", "path": str(path)})
                        self.assertTrue(result.is_error)
                    args = {"name": "My Project", "path": str(checkout)}
                    attached = unwrap_result(await client.call_tool("project_attach", args))
                    second = unwrap_result(await client.call_tool("project_attach", args))
                    self.assertEqual(attached, second)
                    found = unwrap_result(await client.call_tool("project_discover", {"query": "my project"}))
                    self.assertEqual(found[0]["project_id"], attached["id"])
                    self.assertEqual(found[0]["workspace_id"], attached["workspace_id"])
                    status = unwrap_result(await client.call_tool(
                        "dev_git_status", {"workspace_id": attached["workspace_id"]},
                    ))
                    self.assertTrue(status["clean"])
                    metadata = unwrap_result(await client.call_tool(
                        "workspace_metadata_status", {"workspace_id": attached["workspace_id"]},
                    ))
                    self.assertEqual(metadata["beads"]["status"], "missing")
                    self.assertEqual(metadata["openspec"]["status"], "missing")
                    denied_source = await client.call_tool(
                        "dev_read_file", {
                            "workspace_id": attached["workspace_id"], "path": "README.md",
                        },
                    )
                    self.assertTrue(denied_source.is_error)
                    denied = await client.call_tool("dev_task_create", {
                        "workspace_id": attached["workspace_id"],
                        "title": "not allowed", "description": "project-management profile",
                        "idempotency_key": "project-management-denied",
                    })
                    self.assertTrue(denied.is_error)

    async def test_persistent_merge_preview_requires_full_access_but_comparison_does_not(self):
        pair = {"target_workspace_id": "target", "source_workspace_id": "source"}
        with (
            patch("mcp_lab.project_git.merge_preview", return_value={"plan_id": "example"}) as preview,
            patch("mcp_lab.project_git.compare_repositories", return_value={"duplicate_clone": False}),
        ):
            for profile in ({"read_only": True}, {"project_management": True}):
                with self.subTest(profile=profile):
                    async with Client(create_server(**profile)) as client:
                        compared = await client.call_tool("project_git_compare", pair)
                        refused = await client.call_tool("project_git_merge_preview", pair)
                    self.assertFalse(compared.is_error)
                    self.assertTrue(refused.is_error)
                    self.assertIn("does not authorize", refused.content[0].text)
                    preview.assert_not_called()
            async with Client(create_server()) as client:
                allowed = await client.call_tool("project_git_merge_preview", pair)
            self.assertEqual(unwrap_result(allowed)["plan_id"], "example")
            preview.assert_called_once()

    async def test_merge_apply_reports_safe_refusals_without_native_diagnostics(self):
        from mcp_lab.broker import BrokerError
        from mcp_lab.project_git import ProjectGitError

        args = {"plan_id": "0" * 32, "confirmed": True}
        conflict = ProjectGitError("private diagnostic")
        conflict.__cause__ = BrokerError("private diagnostic", code="conflict")
        async with Client(create_server()) as client:
            unconfirmed = await client.call_tool("project_git_merge_apply", {"plan_id": args["plan_id"]})
            self.assertTrue(unconfirmed.is_error)
            self.assertIn("explicit confirmation", unconfirmed.content[0].text)
            missing = await client.call_tool("project_git_merge_apply", args)
            self.assertTrue(missing.is_error)
            self.assertIn("project_git_merge_preview", missing.content[0].text)
            for failure, hint in (
                (ProjectGitError("merge result branch is missing or has changed; no branch was written"), "branch"),
                (conflict, "conflict"),
                (ProjectGitError("merge plan has expired: private diagnostic"), "check the result"),
            ):
                with self.subTest(hint=hint), patch("mcp_lab.project_git.merge_apply", side_effect=failure):
                    response = await client.call_tool("project_git_merge_apply", args)
                    self.assertTrue(response.is_error)
                    self.assertIn(hint, response.content[0].text)
                    self.assertNotIn("private diagnostic", str(response))

    async def test_workspace_rename_preserves_project_and_workspace_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            checkout = root / "repo"
            checkout.mkdir()
            subprocess.run(["git", "init", "-q", str(checkout)], check=True, timeout=10)
            other = root / "other"
            other.mkdir()
            with patch.dict(os.environ, {
                "MCP_LAB_STATE_DIR": str(root / "state"),
                "MCP_LAB_PROJECTS_ROOT": str(root),
            }):
                async with Client(create_server()) as client:
                    project = unwrap_result(await client.call_tool(
                        "project_attach", {"name": "VPN/Tachyon", "path": str(checkout)},
                    ))
                    register_workspace("Other", other)
                    args = {"workspace_id": project["workspace_id"], "name": "VPN", "confirm_name": "VPN/Tachyon"}
                    mismatch = await client.call_tool("workspace_rename", dict(args, confirm_name="wrong"))
                    conflict = await client.call_tool("workspace_rename", dict(args, name="other"))
                    self.assertTrue(mismatch.is_error)
                    self.assertTrue(conflict.is_error)
                    self.assertEqual(unwrap_result(await client.call_tool("project_list", {})), [project])
                    renamed = unwrap_result(await client.call_tool("workspace_rename", args))
                    retry = unwrap_result(await client.call_tool("workspace_rename", args))
                    self.assertEqual(renamed, retry)
                    self.assertEqual(renamed["id"], project["workspace_id"])
                    self.assertEqual(renamed["path"], str(checkout))
                    self.assertEqual(renamed["name"], "VPN")
                    self.assertEqual(unwrap_result(await client.call_tool("project_list", {})), [dict(project, name="VPN")])

    async def test_workspace_unregister_preview_is_read_only_and_mutation_is_guarded(self):
        with tempfile.TemporaryDirectory() as state_dir, tempfile.TemporaryDirectory() as workspace:
            with patch.dict(
                os.environ,
                {"MCP_LAB_ROOT": str(ROOT), "MCP_LAB_STATE_DIR": state_dir},
                clear=False,
            ):
                async with Client(create_server()) as client:
                    workspace_id = register_workspace("example", Path(workspace)).id
                    preview = await client.call_tool(
                        "workspace_unregister_preview", {"workspace_id": workspace_id},
                    )
                    self.assertTrue(unwrap_result(preview)["can_unregister"])

                    mismatch = await client.call_tool("workspace_unregister", {
                        "workspace_id": workspace_id, "confirm_name": "Example",
                    })
                    self.assertTrue(mismatch.is_error)
                    still_registered = await client.call_tool("workspace_list", {})
                    self.assertEqual(len(unwrap_result(still_registered)), 1)

                    removed = await client.call_tool("workspace_unregister", {
                        "workspace_id": workspace_id, "confirm_name": "example",
                    })
                    self.assertEqual(unwrap_result(removed)["id"], workspace_id)
                    self.assertTrue(Path(workspace).is_dir())

    async def test_native_read_errors_are_safe_and_actionable_across_profiles(self):
        from mcp_lab.beads import BeadsReadError
        from mcp_lab.openspec import OpenSpecError
        from mcp_lab.state import WorkspaceResolutionError

        secret = "internal-token-and-private-path"
        cases = (
            ("dev_tasks", "mcp_lab.developer.list_ready_tasks", BeadsReadError(secret, code="native_read_failed"), "beads.native_read_failed"),
            ("dev_task_search", "mcp_lab.developer.search_tasks", BeadsReadError(secret, code="metadata_missing"), "beads.metadata_missing"),
            ("dev_tasks", "mcp_lab.developer.list_ready_tasks", WorkspaceResolutionError(secret), "beads.workspace_unavailable"),
            ("dev_tasks", "mcp_lab.developer.list_ready_tasks", PermissionError(secret), "beads.metadata_inaccessible"),
            ("openspec_list", "mcp_lab.openspec.list_items", OpenSpecError(secret, code="metadata_missing"), "openspec.metadata_missing"),
            ("openspec_list", "mcp_lab.openspec.list_items", OpenSpecError(secret, code="timeout"), "openspec.timeout"),
            ("openspec_list", "mcp_lab.openspec.list_items", OpenSpecError(secret, code="arbitrary"), "openspec.operation_failed"),
        )
        for profile in ({}, {"read_only": True}, {"project_management": True}):
            async with Client(create_server(**profile)) as client:
                for name, target, failure, code in cases:
                    with self.subTest(profile=profile, tool=name, code=code), patch(target, side_effect=failure):
                        result = await client.call_tool(name, {"workspace_id": "w1"})
                        self.assertTrue(result.is_error)
                        body = " ".join(getattr(item, "text", "") for item in result.content)
                        self.assertIn(code, body)
                        self.assertNotIn(secret, body)

    async def test_parallel_developer_calls_share_configured_limit(self):
        import threading

        gate = threading.Barrier(2)
        def verify(run_id, *_args):
            gate.wait(timeout=5)
            return {"status": "verified", "run_id": run_id}

        with patch.dict(os.environ, {"MCP_LAB_DEV_MAX_INFLIGHT": "2"}):
            async with Client(create_server()) as client:
                with (
                    patch("mcp_lab.developer.submit_patch", side_effect=verify),
                    patch("mcp_lab.developer.review_work", side_effect=verify),
                ):
                    results = await asyncio.wait_for(asyncio.gather(
                        client.call_tool("dev_submit_patch", {
                            "run_id": "r1", "attempt_id": "tok", "patch": "diff --git a/x b/x",
                        }),
                        client.call_tool("dev_review", {
                            "run_id": "r2", "attempt_id": "tok",
                        }),
                    ), timeout=10)
                    self.assertEqual(
                        {unwrap_result(result)["run_id"] for result in results}, {"r1", "r2"},
                    )

    async def test_logical_sessions_are_distinct_and_thread_scoped(self):
        from mcp_lab import developer

        async with Client(create_server()) as client:
            sessions = [
                unwrap_result(result) for result in await asyncio.gather(*(
                    client.call_tool("dev_session_open", {}) for _ in range(100)
                ))
            ]
            self.assertEqual(len({item["session_id"] for item in sessions}), 100)
            self.assertEqual(len({item["session_token"] for item in sessions}), 100)
            first, second = sessions[:2]
            legacy = developer.server_principal()

            def observed(*args):
                return {"principal": developer.server_principal()}

            with patch("mcp_lab.developer.submit_patch", side_effect=observed):
                async def submit(session):
                    args = {"run_id": "r1", "attempt_id": "attempt", "patch": "diff --git a/x b/x"}
                    if session is not None:
                        args["session_token"] = session["session_token"]
                    return unwrap_result(await client.call_tool("dev_submit_patch", args))

                results = await asyncio.gather(submit(first), submit(second), submit(None))
                self.assertEqual([item["principal"] for item in results],
                                 [first["session_id"], second["session_id"], legacy])
                bad = first["session_token"][:-1] + ("1" if first["session_token"][-1] == "0" else "0")
                forged = await client.call_tool("dev_submit_patch", {
                    "run_id": "r1", "attempt_id": "attempt", "patch": "diff --git a/x b/x",
                    "session_token": bad,
                })
                self.assertTrue(forged.is_error)
                self.assertNotIn(bad, str(forged.content))

            run = {"beads_principal": first["session_id"], "beads_attempt": "attempt"}
            with patch("mcp_lab.developer.get_run", return_value=run):
                for session in (second, None):
                    args = {"run_id": "a" * 32, "attempt_id": "attempt", "patch": "diff --git a/x b/x"}
                    if session is not None:
                        args["session_token"] = session["session_token"]
                    self.assertTrue((await client.call_tool("dev_submit_patch", args)).is_error)
            self.assertEqual(developer.server_principal(), legacy)

        for profile in ({"read_only": True}, {"project_management": True}):
            async with Client(create_server(**profile)) as client:
                self.assertTrue((await client.call_tool("dev_session_open", {})).is_error)

    async def test_session_token_is_invalid_after_process_key_changes(self):
        from mcp_lab import developer

        issued = developer.open_agent_session()
        with patch.object(developer, "_SESSION_KEY", b"new-key" * 4):
            with self.assertRaisesRegex(ValueError, "invalid or expired"):
                with developer.session_scope(issued["session_token"]):
                    self.fail("expired session accepted")

    async def test_dev_tools_delegate_to_the_developer_services(self):
        with tempfile.TemporaryDirectory() as state_dir:
            with patch.dict(
                os.environ,
                {"MCP_LAB_ROOT": str(ROOT), "MCP_LAB_STATE_DIR": state_dir},
                clear=False,
            ):
                async with Client(create_server()) as client:
                    with (
                        patch("mcp_lab.developer.list_ready_tasks", return_value=[{"id": "t"}]) as tasks,
                        patch("mcp_lab.developer.resolve_claim_profile", return_value={
                            "id": "python-tests", "worker_image": "img", "check": ["pytest"],
                            "memory_bytes": 1024,
                        }) as resolved_profile,
                        patch("mcp_lab.developer.claim_task", return_value={"status": "claimed"}) as claim,
                        patch("mcp_lab.developer.run_context", return_value={"kind": "run"}) as context,
                        patch("mcp_lab.developer.submit_patch", return_value={"status": "verified"}) as submit,
                        patch("mcp_lab.developer.publish_local", return_value={"status": "created"}) as local_publish,
                        patch("mcp_lab.developer.heartbeat_work", return_value={"ownership_current": True}) as heartbeat,

                        patch("mcp_lab.developer.run_results", return_value={"status": "verified"}) as results,
                        patch("mcp_lab.developer.queue_view", return_value={"queued": 0}) as queue,
                    ):
                        listed = await client.call_tool("dev_tasks", {"workspace_id": "w1"})
                        self.assertEqual(unwrap_result(listed), [{"id": "t"}])
                        tasks.assert_called_once_with("w1")

                        from mcp_lab import developer

                        principal = developer.server_principal()
                        claimed = await client.call_tool("dev_claim", {
                            "task_id": "t1", "workspace_id": "w1", "profile_id": "python-tests",
                            "agent_id": "agent-a", "spec_change": "my-change", "project_id": "proj",
                        })
                        self.assertEqual(unwrap_result(claimed), {"status": "claimed"})
                        resolved_profile.assert_called_once_with("t1", "w1", "python-tests")
                        claim.assert_called_once_with(
                            "t1", "w1", principal, "img", ["pytest"],
                            agent_id="agent-a", spec_change="my-change", project_id="proj",
                            allow_same_owner=False,
                            memory_bytes=1024, timeout_seconds=None,
                        )


                        # Pure reads: no agent_id, no attempt token.
                        viewed = await client.call_tool(
                            "dev_context", {"target": "t1", "workspace_id": "w1"},
                        )
                        self.assertEqual(unwrap_result(viewed), {"kind": "run"})
                        context.assert_called_once_with(
                            "t1", principal=principal, workspace_id="w1",
                            text_field=None, text_offset=0, text_limit=2000, can_write=True,
                        )
                        context.reset_mock()
                        await client.call_tool("dev_context", {
                            "target": "t1", "workspace_id": "w1", "text_field": "notes",
                            "text_offset": 50, "text_limit": 100,
                        })
                        context.assert_called_once_with(
                            "t1", principal=principal, workspace_id="w1",
                            text_field="notes", text_offset=50, text_limit=100, can_write=True,
                        )

                        patch_text = "diff --git a/example.py b/example.py\n"
                        submitted = await client.call_tool(
                            "dev_submit_patch",
                            {"run_id": "r1", "attempt_id": "tok", "patch": patch_text},
                        )
                        self.assertEqual(unwrap_result(submitted), {"status": "verified"})
                        submit.assert_called_once_with("r1", "tok", patch_text)

                        published = await client.call_tool(
                            "dev_publish_local",
                            {"run_id": "r1", "attempt_id": "tok", "confirmed": True},
                        )
                        self.assertEqual(unwrap_result(published), {"status": "created"})
                        local_publish.assert_called_once_with("r1", "tok", confirmed=True)

                        renewed = await client.call_tool(
                            "dev_heartbeat", {"run_id": "r1", "attempt_id": "tok"},
                        )
                        self.assertEqual(unwrap_result(renewed), {"ownership_current": True})
                        heartbeat.assert_called_once_with(
                            "r1", principal=principal, attempt_id="tok",
                        )


                        outcome = await client.call_tool(
                            "dev_results", {"run_id": "r1"},
                        )
                        self.assertEqual(unwrap_result(outcome), {"status": "verified"})
                        results.assert_called_once_with(
                            "r1", principal=principal, can_write=True,
                        )

                        depth = await client.call_tool("dev_queue", {})
                        self.assertEqual(unwrap_result(depth), {"queued": 0})
                        queue.assert_called_once_with()

    async def test_codebase_tools_require_registered_workspace_and_delegate_to_scout(self):
        with tempfile.TemporaryDirectory() as state_dir, tempfile.TemporaryDirectory() as workspace:
            with patch.dict(
                os.environ,
                {"MCP_LAB_ROOT": str(ROOT), "MCP_LAB_STATE_DIR": state_dir},
                clear=False,
            ):
                async with Client(create_server()) as client:
                    workspace_id = register_workspace("example", Path(workspace)).id
                    expected = {
                        "workspace_id": workspace_id,
                        "workspace_name": "example",
                        "project_id": "mcp-lab-test",
                        "git_head_sha": "a" * 40,
                        "verified_coverage": ["src/main.py"],
                        "navigation_only": False,
                        "graph_result": {"results": []},
                    }
                    with patch("mcp_lab.codebase.query_graph", return_value=expected) as query:
                        result = await client.call_tool(
                            "codebase_search",
                            {
                                "workspace_id": workspace_id,
                                "query": "main",
                                "coverage_paths": ["src/main.py"],
                                "limit": 5,
                            },
                        )
                    data = unwrap_result(result)
                    self.assertEqual(data["workspace_id"], workspace_id)
                    self.assertEqual(data["workspace_name"], "example")
                    self.assertEqual(data["git_head_sha"], "a" * 40)
                    query.assert_called_once_with(
                        ROOT,
                        workspace_id,
                        operation="search_graph",
                        query="main",
                        offset=0,
                        limit=5,
                        coverage_paths=("src/main.py",),
                    )

                    with patch("mcp_lab.codebase.query_graph", return_value={**expected, "navigation_only": True}) as query:
                        traced = await client.call_tool(
                            "codebase_trace",
                            {
                                "workspace_id": workspace_id,
                                "function_name": "main",
                                "coverage_paths": ["src/main.py"],
                                "direction": "inbound",
                                "depth": 2,
                                "limit": 10,
                            },
                        )
                    self.assertTrue(unwrap_result(traced)["navigation_only"])
                    self.assertEqual(query.call_args.kwargs["operation"], "trace_path")

                    unknown = await client.call_tool(
                        "codebase_search",
                        {
                            "workspace_id": "unknown-workspace",
                            "query": "main",
                            "coverage_paths": ["src/main.py"],
                        },
                    )
                    self.assertTrue(unknown.is_error)

    def test_status_snapshot_preserves_independent_fallback(self):
        with tempfile.TemporaryDirectory() as state_dir, _clean_root_with_manifest() as root:
            with patch.dict(
                os.environ,
                {"MCP_LAB_ROOT": str(root), "MCP_LAB_STATE_DIR": state_dir},
                clear=False,
            ):
                with patch("mcp_lab.artifacts.component_snapshot", side_effect=OSError("report unavailable")), patch("mcp_lab.artifacts.component_inventory", return_value=[
                    {
                        "qualification": "pending",
                        "installed": False,
                        "installation_model": "project-local",
                    }
                ]) as inventory:
                    status = lab_status_snapshot()
            inventory.assert_called_once_with(root, verify_integrity=False)
            # The integrity aggregate runs independently of the patched inventory:
            # with nothing installed under the disposable root it reports partial.
            self.assertEqual(status.component_integrity_status, "partial")

    async def test_lab_backup_lifecycle(self):
        with tempfile.TemporaryDirectory() as state_dir, _clean_root_with_manifest() as root:
            with patch.dict(os.environ, {"MCP_LAB_ROOT": str(root), "MCP_LAB_STATE_DIR": state_dir}, clear=False):
                async with Client(create_server()) as client:
                    # Initialize the state registry so a backup has a database to snapshot.
                    await client.call_tool("lab_status", {})
                    created = await client.call_tool("lab_backup", {"action": "create"})
                    self.assertFalse(created.is_error)
                    created_data = unwrap_result(created)
                    self.assertIn("id", created_data)
                    verified = await client.call_tool(
                        "lab_backup", {"action": "verify", "reference": created_data["id"]}
                    )
                    self.assertFalse(verified.is_error)
                    restore = {"action": "restore", "reference": created_data["id"]}
                    for extra in ({}, {"confirmed": False}, {"confirmed": "true"}):
                        denied = await client.call_tool("lab_backup", {**restore, **extra})
                        self.assertTrue(denied.is_error)
                    restored = await client.call_tool(
                        "lab_backup", {**restore, "confirmed": True}
                    )
                    self.assertFalse(restored.is_error)
                    unknown = await client.call_tool("lab_backup", {"action": "bogus"})
                    self.assertTrue(unknown.is_error)

    def test_server_initialize_and_tools_list_defer_domain_adapter_imports(self):
        with tempfile.TemporaryDirectory() as state_dir:
            script = """
import asyncio
import sys
from mcp import Client
from mcp_lab.server import create_server

async def main():
    async with Client(create_server()) as client:
        await client.list_tools()

asyncio.run(main())
eager = sorted(
    name for name in ("mcp_lab.artifacts", "mcp_lab.state", "mcp_lab.codebase")
    if name in sys.modules
)
if eager:
    raise SystemExit(f"domain adapters imported during initialize/tools/list: {eager}")
"""
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(ROOT / "src")
            environment["MCP_LAB_STATE_DIR"] = state_dir
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=ROOT,
                env=environment,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_claim_rejects_unknown_arguments_before_profile_resolution(self):
        args = {"task_id": "fixture-claim", "workspace_id": "fixture-workspace"}
        with patch(
            "mcp_lab.developer.resolve_claim_profile", side_effect=AssertionError("unexpected profile lookup"),
        ) as resolve:
            async with Client(create_server()) as client:
                for key in ("worker_image", "check", "argv", "ctx", "unknown"):
                    with self.subTest(key=key):
                        result = await client.call_tool("dev_claim", {**args, key: "private input"})
                        self.assertTrue(result.is_error)
                        self.assertIn("unexpected dev_claim arguments", result.content[0].text)
                        self.assertNotIn("private input", result.content[0].text)
        resolve.assert_not_called()

    async def test_claim_tool_uses_only_operator_owned_test_profiles(self):
        profiles = {
            "python-tests": {
                "worker_image": "mcp-lab:test-worker",
                "check": ["/usr/local/bin/python", "-m", "pytest"],
                "memory_bytes": 1024,
            },
        }
        with patch.dict(os.environ, {
            "MCP_LAB_TEST_PROFILES_JSON": json.dumps(profiles),
            "MCP_LAB_DEFAULT_TEST_PROFILE": "python-tests",
        }, clear=False):
            # The same read-only discovery surface is advertised to every
            # connection profile, but only safe identifiers leave the Core.
            for connection_profile in ({}, {"read_only": True}, {"project_management": True}):
                async with Client(create_server(**connection_profile)) as client:
                    listed = unwrap_result(await client.call_tool("dev_test_profiles", {}))
                    self.assertEqual(listed["default_profile_id"], "python-tests")
                    self.assertEqual(
                        listed["profiles"],
                        [{"id": "python-tests", "default": True}],
                    )
                    serialized = json.dumps(listed)
                    self.assertNotIn("worker_image", serialized)
                    self.assertNotIn('"check"', serialized)
                    self.assertNotIn("mcp-lab:test-worker", serialized)
                    self.assertNotIn("/usr/local/bin/python", serialized)
                    self.assertNotIn("memory_bytes", serialized)

            async with Client(create_server()) as client:
                tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                self.assertNotIn("dev_submit", tools)
                self.assertNotIn("dev_publish", tools)
                self.assertIn("dev_publish_export", tools)
                self.assertIn("dev_publish_local", tools)
                local_properties = tools["dev_publish_local"].input_schema["properties"]
                self.assertIn("run_id", local_properties)
                self.assertIn("attempt_id", local_properties)
                self.assertIn("confirmed", local_properties)
                self.assertIn("dev_record_publication", tools)
                publication_properties = tools["dev_record_publication"].input_schema["properties"]
                self.assertIn("confirmed", publication_properties)
                properties = tools["dev_claim"].input_schema["properties"]
                self.assertIn("profile_id", properties)
                for name in ("dev_claim", "dev_submit_patch", "dev_review"):
                    description = tools[name].description or ""
                    self.assertIn("ownership", description, name)
                    self.assertIn("attempt.id", description, name)
                self.assertNotIn("worker_image", properties)
                self.assertNotIn("check", properties)
                self.assertNotIn("patch_path", properties)
                self.assertNotIn("executor", properties)
                self.assertNotIn("memory_bytes", properties)

    async def test_capacity_view_exposes_estimates_not_execution_settings(self):
        from mcp_lab.resources import ResourceReport

        profile = {"worker_image": "private-image", "check": ["/private-check"],
                   "memory_bytes": 2**30, "cpus": 0.5}
        health = {"status": "ok", "current": {"cpus": 0}, "available": {
            "workers": None, "cpus": 4, "memory_bytes": 2**33, "pids": 1024,
        }}
        with (
            tempfile.TemporaryDirectory() as root,
            patch.dict(os.environ, {"MCP_LAB_TEST_PROFILES_JSON": json.dumps({"half": profile}),
                                    "MCP_LAB_DEFAULT_TEST_PROFILE": "half"}),
            patch("mcp_lab.developer.report", return_value=ResourceReport(4, 2**31, 2**32)),
            patch("mcp_lab.broker.query_broker_capacity", return_value=health),
        ):
            workspace = register_workspace("empty", Path(root))
            for mode in ({}, {"read_only": True}, {"project_management": True}):
                async with Client(create_server(**mode)) as client:
                    response = await client.call_tool(
                        "dev_queue", {"workspace_id": workspace.id, "view": "capacity"},
                    )
                    self.assertFalse(response.is_error)
                    view = unwrap_result(response)
                    self.assertTrue(view["advisory"])
                    self.assertEqual(view["workspace_id"], workspace.id)
                    self.assertEqual(view["standard_worker_slots"], 4)
                    self.assertEqual(view["profile_slots"], {"half": 2})
                    for private in ("private-", "memory_bytes", "cpus", "worker_image", "check", root):
                        self.assertNotIn(private, json.dumps(view))

    async def test_workspace_git_status_is_available_but_source_reads_require_full_profile(self):
        from mcp_lab.state import register_workspace

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            repo = root / "repo"
            repo.mkdir()
            environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}, clear=False)
            environment.start()
            try:
                subprocess.run(["git", "init", "-q"], cwd=repo, check=True, timeout=30)
                subprocess.run(["git", "config", "user.name", "MCP Lab Test"], cwd=repo, check=True, timeout=30)
                subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True, timeout=30)
                source = repo / "source.py"
                source.write_text("value = 1\n", encoding="utf-8")
                subprocess.run(["git", "add", "source.py"], cwd=repo, check=True, timeout=30)
                subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True, timeout=30)
                workspace_id = register_workspace("workspace read fixture", repo).id
                async with Client(create_server()) as client:
                    head = unwrap_result(await client.call_tool(
                        "dev_read_file", {"workspace_id": workspace_id, "path": "source.py"},
                    ))
                    self.assertEqual(head["content"], "value = 1\n")
                    source.write_text("value = 2\n", encoding="utf-8")
                    worktree = unwrap_result(await client.call_tool(
                        "dev_read_file", {
                            "workspace_id": workspace_id, "path": "source.py", "revision": "worktree",
                        },
                    ))
                    self.assertEqual(worktree["content"], "value = 2\n")
                async with Client(create_server(read_only=True)) as client:
                    status = unwrap_result(await client.call_tool(
                        "dev_git_status", {"workspace_id": workspace_id},
                    ))
                    self.assertFalse(status["clean"])
                    denied_read = await client.call_tool(
                        "dev_read_file", {"workspace_id": workspace_id, "path": "source.py"},
                    )
                    self.assertTrue(denied_read.is_error)
            finally:
                environment.stop()

    async def test_explicit_personal_documents_are_read_only_and_outside_workflow_history(self):
        with tempfile.TemporaryDirectory() as collection, tempfile.TemporaryDirectory() as state_dir:
            root = Path(collection)
            (root / "notes.md").write_text("private personal note", encoding="utf-8")
            environment = {
                "MCP_LAB_STATE_DIR": state_dir,
                "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": json.dumps({"personal": str(root)}),
                "MCP_LAB_DOCUMENT_COLLECTIONS_BASE": "",
            }
            with patch.dict(os.environ, environment, clear=False):
                for profile in ({"read_only": True}, {"project_management": True}):
                    async with Client(create_server(**profile)) as client:
                        for tool, args in (
                            ("documents_collections", {}),
                            ("documents_list", {"collection_id": "personal"}),
                            ("documents_read", {"collection_id": "personal", "path": "notes.md"}),
                        ):
                            response = await client.call_tool(tool, args)
                            self.assertTrue(response.is_error)
                            self.assertNotIn("private personal note", str(response))
                            self.assertNotIn(str(root), str(response))
                async with Client(create_server()) as client:
                    self.assertEqual(
                        unwrap_result(await client.call_tool("documents_collections", {})),
                        {"collections": ["personal"]},
                    )
                    listed = unwrap_result(await client.call_tool(
                        "documents_list", {"collection_id": "personal", "path": ""},
                    ))
                    self.assertEqual([item["name"] for item in listed["entries"]], ["notes.md"])
                    self.assertNotIn(str(root), json.dumps(listed))
                    read = unwrap_result(await client.call_tool(
                        "documents_read", {"collection_id": "personal", "path": "notes.md"},
                    ))
                    self.assertEqual(read["content"], "private personal note")
                    self.assertNotIn(str(root), json.dumps(read))
                    queue = unwrap_result(await client.call_tool("dev_queue", {}))
                    self.assertEqual(queue["recent_runs"], [])

    async def test_document_read_error_does_not_log_document_bytes(self):
        with tempfile.TemporaryDirectory() as collection:
            (Path(collection) / "broken.txt").write_bytes(b"private-sentinel\xff")
            with patch.dict(os.environ, {
                "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": json.dumps({"notes": collection}),
                "MCP_LAB_DOCUMENT_COLLECTIONS_BASE": "",
            }), self.assertNoLogs("mcp", level="ERROR"):
                async with Client(create_server()) as client:
                    result = await client.call_tool(
                        "documents_read", {"collection_id": "notes", "path": "broken.txt"},
                    )
                    self.assertTrue(result.is_error)
                    self.assertNotIn("private-sentinel", str(result))
                    self.assertNotIn(collection, str(result))

    async def test_unconfigured_personal_documents_are_empty(self):
        with patch.dict(os.environ, {
            "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": "",
            "MCP_LAB_DOCUMENT_COLLECTIONS_BASE": "",
        }, clear=False):
            async with Client(create_server()) as client:
                self.assertEqual(
                    unwrap_result(await client.call_tool("documents_collections", {})),
                    {"collections": []},
                )
                refused = await client.call_tool(
                    "documents_read", {"collection_id": "personal", "path": "notes.md"},
                )
                self.assertTrue(refused.is_error)

    async def test_pinned_superpowers_skills_are_available_in_read_only_profile(self):
        async with Client(create_server(read_only=True)) as client:
            listed = unwrap_result(await client.call_tool("developer_skills_list", {}))
            self.assertEqual(listed["version"], "7.0.2")
            self.assertEqual(len(listed["skills"]), 15)
            skill = unwrap_result(await client.call_tool(
                "developer_skill_read", {"skill_id": "test-driven-development"},
            ))
            self.assertEqual(skill["commit"], "22f0b463e7a5e579904dd6211a520321035526f7")
            self.assertFalse(skill["executable"])
            self.assertIn("RED", skill["content"])

    async def test_real_stdio_initialize_list_and_call(self):
        with tempfile.TemporaryDirectory() as state_dir, _clean_root_with_manifest() as root:
            env = dict(os.environ)
            env["PYTHONPATH"] = str(ROOT / "src")
            env["MCP_LAB_ROOT"] = str(root)
            env["MCP_LAB_STATE_DIR"] = state_dir
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "mcp_lab.cli", "server", "run"],
                env=env,
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    names = {tool.name for tool in listed.tools}
                    self.assertEqual(
                        names,
                        FULL_TOOL_SET,
                    )
                    result = await session.call_tool("lab_status", arguments={})
                    self.assertIsNotNone(result.structured_content)
                    status = unwrap_result(result)
                    self.assertEqual(status["core_status"], "ready")
                    self.assertEqual(status["state_status"], "ready")
                    self.assertEqual(status["installed_developer_component_count"], 0)
                    # Nothing is installed under the disposable root, so the real
                    # aggregate is partial (binary components unavailable, vendored
                    # Superpowers verified by blob SHA), not not_checked.
                    self.assertEqual(status["component_integrity_status"], "partial")
                    self.assertEqual(status["agent_side_developer_component_count"], 1)
                    self.assertEqual(status["registered_workspace_count"], 0)

    async def test_sixteen_concurrent_clients_share_one_state_directory(self):
        # Independent clients never contend with each other: every session
        # initializes and lists its own tool surface, and the shared execution
        # state stays consistent and empty across all of them.
        with tempfile.TemporaryDirectory() as state_dir:
            env = dict(os.environ)
            env["PYTHONPATH"] = str(ROOT / "src")
            env["MCP_LAB_ROOT"] = str(ROOT)
            env["MCP_LAB_STATE_DIR"] = state_dir
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "mcp_lab.cli", "server", "run"],
                env=env,
            )

            async def session_summary(index: int):
                async with stdio_client(params) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        listed = await session.list_tools()
                        result = await session.call_tool("lab_status", arguments={})
                        return index, len(listed.tools), unwrap_result(result)

            summaries = await asyncio.gather(*(session_summary(i) for i in range(16)))
        self.assertEqual(len(summaries), 16)
        for index, tool_count, status in summaries:
            self.assertEqual(tool_count, len(FULL_TOOL_SET), index)
            self.assertEqual(status["core_status"], "ready", index)
            self.assertEqual(status["registered_workspace_count"], 0, index)
            self.assertEqual(status["workflow_queued_runs"], 0, index)
            self.assertEqual(status["workflow_running_runs"], 0, index)

    async def test_read_only_stdio_keeps_catalog_but_denies_mutations(self):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_lab.cli", "server", "run", "--read-only"],
            env=dict(os.environ) | {"PYTHONPATH": str(ROOT / "src")},
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                self.assertEqual(
                    {tool.name for tool in tools.tools},
                    FULL_TOOL_SET,
                )
                preview = await session.call_tool(
                    "workspace_unregister_preview", {"workspace_id": "missing"},
                )
                self.assertFalse(unwrap_result(preview)["found"])
                denied_unregister = await session.call_tool(
                    "workspace_unregister", {"workspace_id": "missing", "confirm_name": "missing"},
                )
                denied_create = await session.call_tool("dev_task_create", {
                    "workspace_id": "missing", "title": "blocked", "description": "blocked",
                    "idempotency_key": "read-only-denied",
                })
                denied_local = await session.call_tool("dev_publish_local", {
                    "run_id": "0" * 32, "attempt_id": "0" * 32, "confirmed": True,
                })
                denied_source_read = await session.call_tool("dev_read_file", {
                    "workspace_id": "missing", "path": "README.md",
                })
                denied_preview = await session.call_tool("dev_publish_preview", {
                    "run_id": "0" * 32,
                })
                denied_paged_preview = await session.call_tool("dev_publish_preview", {
                    "run_id": "0" * 32, "page_offset": 0,
                })
                self.assertTrue(denied_paged_preview.is_error)
                denied_export = await session.call_tool("dev_publish_export", {
                    "run_id": "0" * 32, "attempt_id": "0" * 32, "confirmed": True,
                })
                self.assertTrue(denied_unregister.is_error)
                self.assertTrue(denied_create.is_error)
                self.assertTrue(denied_local.is_error)
                self.assertTrue(denied_source_read.is_error)
                self.assertTrue(denied_preview.is_error)
                self.assertTrue(denied_export.is_error)
                claimed = await session.call_tool(
                    "dev_claim", {"workspace_id": "missing", "task_id": "missing"},
                )
                self.assertTrue(claimed.is_error)

    async def test_infrastructure_tools_expose_only_read_only_snapshots(self):
        host = {"execution_scope": "container", "network": {"interfaces": [], "default_ipv4_routes": []}}
        docker = {"status": "unavailable", "reason": "ssh_context_not_configured", "count": 0, "containers": []}
        with (
            patch("mcp_lab.infrastructure.host_network_snapshot", return_value=host),
            patch("mcp_lab.infrastructure.docker_inventory", return_value=docker),
        ):
            async with Client(create_server(read_only=True)) as client:
                names = {tool.name for tool in (await client.list_tools()).tools}
                self.assertEqual(names, FULL_TOOL_SET)
                self.assertIn("infrastructure_plan", names)
                host_result = await client.call_tool("host_diagnostics", {})
                docker_result = await client.call_tool("docker_inventory", {})
                denied_plan = await client.call_tool("infrastructure_plan", {
                    "target_id": "missing", "operation_id": "docker.container.stop",
                    "idempotency_key": "read-only-infra-denied", "arguments": {},
                })
                self.assertTrue(denied_plan.is_error)
        self.assertEqual(unwrap_result(host_result), host)
        self.assertEqual(unwrap_result(docker_result), docker)

    async def test_infrastructure_tools_register_evaluate_and_plan_typed_calls(self):
        from mcp_lab.infrastructure_state import register_target, set_target_permissions

        with tempfile.TemporaryDirectory() as state_dir:
            with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": state_dir}, clear=False):
                target = register_target("docker host", "docker", "local", privilege_level="rootless")
                set_target_permissions(target.id, ["docker.inventory", "docker.container.stop"])
                async with Client(create_server()) as client:
                    targets = unwrap_result(await client.call_tool("infrastructure_targets", {}))
                    self.assertEqual(len(targets), 1)
                    self.assertEqual(targets[0]["id"], target.id)
                    self.assertEqual(targets[0]["provider"], "docker")

                    policy = unwrap_result(
                        await client.call_tool(
                            "infrastructure_policy",
                            {"target_id": target.id, "operation_id": "docker.inventory", "arguments": {}},
                        )
                    )
                    self.assertTrue(policy["allowed"])
                    self.assertFalse(policy["requires_confirmation"])

                    plan = unwrap_result(
                        await client.call_tool(
                            "infrastructure_plan",
                            {
                                "target_id": target.id,
                                "operation_id": "docker.inventory",
                                "idempotency_key": "server-plan-0001",
                                "arguments": {},
                            },
                        )
                    )
                    self.assertEqual(plan["status"], "confirmed")
                    self.assertFalse(plan["requires_confirmation"])

                    reconciled = unwrap_result(await client.call_tool("infrastructure_reconcile", {}))
                    self.assertEqual(reconciled, [])

    async def test_busy_maintenance_barrier_is_a_retryable_tool_error(self):
        """A backup holding the barrier must not crash a tool or the Core session."""
        import fcntl

        state = Path(os.environ["MCP_LAB_STATE_DIR"])
        descriptor = os.open(
            str(state.with_name(state.name + ".maintenance.lock")),
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600,
        )
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        try:
            async with Client(create_server()) as client:
                busy = await client.call_tool("dev_queue", {})
                self.assertTrue(busy.is_error)
                self.assertIn("busy with maintenance", busy.content[0].text)
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            # The same connection pattern succeeds as soon as the barrier frees.
            async with Client(create_server()) as client:
                self.assertFalse((await client.call_tool("dev_queue", {})).is_error)
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

if __name__ == "__main__":
    unittest.main()
