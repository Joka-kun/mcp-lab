"""End-to-end integration through MCP + native Beads + SQLite.

Unlike the FakeBeads unit tests, this drives the real pinned ``bd``
binary, the real SQLite run store and the real MCP tool surface: a task
is created in a native Beads store, claimed through ``dev_claim``, the
result is verified through ``dev_submit_patch``, the lease is renewed through
``dev_heartbeat`` and the task is CAS-closed through ``dev_complete``.

Skipped unless ``MCP_LAB_TEST_BEADS_BIN`` points to the pinned ``bd``
executable (installed on the mini-PC verification host), so the default
suite never depends on the native binary.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BD = os.environ.get("MCP_LAB_TEST_BEADS_BIN", "")

PATCH = """diff --git a/value.txt b/value.txt
--- a/value.txt
+++ b/value.txt
@@ -1 +1 @@
-before
+after
"""


@unittest.skipUnless(
    BD and Path(BD).is_file(),
    "set MCP_LAB_TEST_BEADS_BIN to the pinned bd executable to run this integration test",
)
class RealBeadsIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_dev_tools_drive_a_native_beads_task_end_to_end(self):
        from mcp import Client
        from mcp_lab import beads
        from mcp_lab.orchestrator import _locked_run, _save
        from mcp_lab.state import register_workspace

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        environment = patch.dict(os.environ, {
            "MCP_LAB_STATE_DIR": str(root / "state"),
            "MCP_LAB_ROOT": str(root),
            "MCP_LAB_EXECUTION_MODE": "broker",
            "MCP_LAB_BROKER_SOCKET": str(root / "broker.sock"),
            "MCP_LAB_WORKER_IMAGE": "sha256:" + "a" * 64,
            "MCP_LAB_WORKER_CHECK": '["/usr/local/bin/python", "-m", "unittest"]',
            "MCP_LAB_WORKER_REVIEWER": "/opt/mcp-lab-review/review",
        })
        environment.start()
        self.addCleanup(environment.stop)
        home = root / "home"
        home.mkdir()
        repo = root / "repo"
        repo.mkdir()
        git_env = {
            "HOME": str(home),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "CI": "true",
            "BD_DISABLE_METRICS": "1",
            "PATH": os.defpath,
        }

        def bd(*arguments: str, cwd: Path = repo) -> str:
            return subprocess.run(
                [BD, *arguments], cwd=str(cwd), env=git_env,
                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=120, check=True,
            ).stdout.strip()

        subprocess.run(
            ["git", "init", "-q"], cwd=str(repo), check=True,
            env={**git_env, "HOME": str(home)}, timeout=30,
        )
        for key, value in (("user.name", "Test"), ("user.email", "test@example.test")):
            subprocess.run(
                ["git", "-c", f"{key}={value}", "config", key, value],
                cwd=str(repo), check=True, env=git_env, timeout=30,
            )
        (repo / "value.txt").write_text("before\n")
        subprocess.run(["git", "add", "value.txt"], cwd=str(repo), check=True,
                       env=git_env, timeout=30)
        subprocess.run(
            ["git", "commit", "-qm", "base"], cwd=str(repo), check=True,
            env=git_env, timeout=30,
        )
        bd("init", "--skip-agents", "--skip-hooks", "--non-interactive", "--prefix", "mcp")
        task_id = bd("create", "Integration fixture", "-p", "1", "--silent")
        self.assertRegex(task_id, r"^[A-Za-z0-9-]+$")

        workspace_id = register_workspace("local", repo).id

        installer = patch(
            "mcp_lab.artifacts.component_install_status", return_value=Path(BD),
        )
        installer.start()
        self.addCleanup(installer.stop)

        def unwrap(result):
            data = result.structured_content or {}
            return data.get("result", data) if isinstance(data, dict) else data

        from mcp_lab.server import create_server

        async with Client(create_server()) as client:
            listed = unwrap(await client.call_tool(
                "dev_tasks", {"workspace_id": workspace_id},
            ))
            self.assertIn(task_id, {item["id"] for item in listed})

            claimed = unwrap(await client.call_tool("dev_claim", {
                "task_id": task_id, "workspace_id": workspace_id,
            }))
            self.assertEqual(claimed["status"], "claimed", claimed)
            run_id, token = claimed["run_id"], claimed["attempt_id"]
            self.assertRegex(token, r"[0-9a-f]{32}")

            # The native ownership is live on the real task.
            self.assertEqual(
                beads.owner_of(root, workspace_id, task_id),
                beads_service_principal(),
            )

            with patch("mcp_lab.orchestrator._launch", return_value=SimpleNamespace(
                stdout="checked\n", stderr="", returncode=0,
            )):
                submitted = unwrap(await client.call_tool("dev_submit_patch", {
                    "run_id": run_id, "attempt_id": token,
                    "patch": PATCH,
                }))
            self.assertEqual(submitted["status"], "verified", submitted)

            renewed = unwrap(await client.call_tool("dev_heartbeat", {
                "run_id": run_id, "attempt_id": token,
            }))
            self.assertTrue(renewed["ownership_current"], renewed)

            tree = get_run_tree(run_id)
            with _locked_run(run_id) as (directory, run):
                run["review"] = {
                    "decision": "approved", "verified_tree": tree, "summary": "ok",
                }
                _save(directory, run)

            completed = unwrap(await client.call_tool("dev_complete", {
                "run_id": run_id, "attempt_id": token,
            }))
            self.assertEqual(completed["status"], "verified", completed)
            self.assertEqual(completed["beads_outcome"]["task_id"], task_id)

            # The real Beads store confirms the CAS close.
            shown = json.loads(bd("show", task_id, "--json", "--brief-deps"))[0]
            self.assertEqual(shown["status"], "closed")
            self.assertEqual(
                shown.get("notes") or shown.get("close_reason"),
                completed["beads_outcome"]["reason"],
            )
            self.assertIsNone(beads.owner_of(root, workspace_id, task_id))

            results = unwrap(await client.call_tool("dev_results", {"run_id": run_id}))
            self.assertEqual(results["status"], "verified")
            self.assertTrue(results["ownership"]["current"])


def beads_service_principal() -> str:
    from mcp_lab import developer

    return developer.server_principal()


def get_run_tree(run_id: str) -> str:
    from mcp_lab.orchestrator import get_run

    return get_run(run_id)["attempts"][-1]["verified_tree"]


if __name__ == "__main__":
    unittest.main()