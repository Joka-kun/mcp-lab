from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from mcp_lab.cli import main
from tests import HermeticStateMixin

ROOT = Path(__file__).resolve().parents[1]


class CLITests(HermeticStateMixin, unittest.TestCase):
    def run_cli(self, arguments: list[str], *, clean_root: bool = False) -> tuple[int, str]:
        output = StringIO()
        with tempfile.TemporaryDirectory() as state_dir:
            if clean_root:
                with tempfile.TemporaryDirectory() as root_dir:
                    root = Path(root_dir)
                    (root / "versions").mkdir(parents=True)
                    (root / "versions" / "components.lock.json").write_text(
                        (ROOT / "versions" / "components.lock.json").read_text(encoding="utf-8"),
                        encoding="utf-8",
                    )
                    with patch.dict(
                        os.environ,
                        {"MCP_LAB_ROOT": str(root), "MCP_LAB_STATE_DIR": state_dir},
                        clear=False,
                    ), redirect_stdout(output):
                        code = main(arguments)
            else:
                with patch.dict(
                    os.environ,
                    {"MCP_LAB_ROOT": str(ROOT), "MCP_LAB_STATE_DIR": state_dir},
                    clear=False,
                ), redirect_stdout(output):
                    code = main(arguments)
        return code, output.getvalue()

    def test_status_outputs_canonical_json(self):
        # Force the local status path: a production Compose state root may exist
        # on the host, which would otherwise switch status to the host snapshot.
        with patch("mcp_lab.status.active_deployment_env", return_value=None):
            code, output = self.run_cli(["status"], clean_root=True)
        payload = json.loads(output)
        self.assertEqual(code, 0)
        self.assertEqual(payload["product"], "MCP Lab")
        self.assertEqual(payload["core_status"], "ready")
        self.assertEqual(payload["state_status"], "ready")
        # Nothing is installed under the disposable test root, so binary components
        # are unavailable while the vendored Superpowers bundle verifies by pinned
        # blob SHA; the real aggregate is therefore partial, not not_checked.
        self.assertEqual(payload["component_integrity_status"], "partial")
        self.assertEqual(payload["registered_workspace_count"], 0)
        self.assertEqual(payload["developer_component_count"], 4)
        self.assertEqual(payload["qualified_developer_component_count"], 4)

    def test_doctor_does_not_initialize_missing_state(self):
        output = StringIO()
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "missing"
            with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}), redirect_stdout(output):
                self.assertEqual(main(["doctor"]), 0)
            self.assertFalse(state.exists())
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["state_directory"], "missing")
        self.assertIsNone(payload["state_free_bytes"])

    def test_native_restore_reports_that_the_backup_destination_needs_attention(self):
        error = StringIO()
        with (
            patch("mcp_lab.cli._require_delegation", return_value=False),
            patch("mcp_lab.backup.restore_beads") as restore,
            redirect_stderr(error),
        ):
            code, output = self.run_cli(
                ["backup", "restore-beads", "fixture", "--workspace-id", "workspace", "--beads-quiesced"]
            )
        self.assertEqual(code, 0)
        restore.assert_called_once()
        self.assertEqual(json.loads(output), {"workspace_id": "workspace", "restored": True})
        self.assertIn("temporary restore copy", error.getvalue())
        self.assertIn("bd backup init", error.getvalue())
        self.assertIn("BACKUP_RESTORE.md", error.getvalue())

    def test_doctor_reports_build_identity(self):
        identity = {
            "product_version": "0.1.0", "mcp_interface_version": 1, "schema_version": 8,
            "git_sha": "f" * 40, "image_id": None,
            "checkout_git_sha": "e" * 40, "git_sha_drift": True,
        }
        with (
            patch("mcp_lab.diagnostics.host_snapshot", return_value={"os": "Linux"}),
            patch("mcp_lab.diagnostics.build_identity", return_value=dict(identity)),
        ):
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["doctor"]), 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["git_sha"], "f" * 40)
        self.assertEqual(payload["checkout_git_sha"], "e" * 40)
        self.assertTrue(payload["git_sha_drift"])
        self.assertEqual(payload["schema_version"], 8)
        self.assertEqual(payload["mcp_interface_version"], 1)

    def test_build_identity_compares_the_stamp_with_the_checkout(self):
        from mcp_lab.diagnostics import build_identity

        stamped = {
            "product_version": "0.1.0", "mcp_interface_version": 1, "schema_version": 8,
            "git_sha": "f" * 40, "image_id": None,
        }
        with (
            patch("mcp_lab.build.stamp", return_value=dict(stamped)),
            patch("mcp_lab.git.run_git", return_value="e" * 40 + "\n"),
        ):
            identity = build_identity()
        self.assertEqual(identity["git_sha"], "f" * 40)
        self.assertEqual(identity["checkout_git_sha"], "e" * 40)
        self.assertTrue(identity["git_sha_drift"])

        with (
            patch("mcp_lab.build.stamp", return_value={**stamped, "git_sha": "unknown"}),
            patch("mcp_lab.git.run_git", return_value="e" * 40 + "\n"),
        ):
            identity = build_identity()
        self.assertFalse(identity["git_sha_drift"])

        with (
            patch("mcp_lab.build.stamp", return_value=dict(stamped)),
            patch("mcp_lab.git.run_git", side_effect=OSError("no git")),
        ):
            identity = build_identity()
        self.assertEqual(identity["checkout_git_sha"], "unknown")
        self.assertFalse(identity["git_sha_drift"])

    def test_infrastructure_status_uses_read_only_snapshot(self):
        expected = {"execution_scope": "container", "network": {"interfaces": [], "default_ipv4_routes": []}}
        with patch("mcp_lab.infrastructure.host_network_snapshot", return_value=expected):
            code, output = self.run_cli(["infra", "status"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), expected)

    def test_docker_inventory_cli_reports_missing_ssh_context(self):
        result = {"status": "unavailable", "reason": "ssh_context_not_configured", "count": 0, "containers": []}
        with patch("mcp_lab.infrastructure.docker_inventory", return_value=result):
            code, output = self.run_cli(["infra", "docker"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output), result)

    def test_components_list_reports_installation_and_qualification(self):
        code, output = self.run_cli(["components", "list"], clean_root=True)
        payload = json.loads(output)
        self.assertEqual(code, 0)
        self.assertEqual(len(payload), 4)
        self.assertEqual(len({item["id"] for item in payload}), 4)
        self.assertTrue(all(item["qualification"] in {"pending", "partial", "qualified"} for item in payload))
        self.assertTrue(all(item["installed"] is False for item in payload))

    def test_components_health_checks_all_binaries_and_reports_failure(self):
        with patch(
            "mcp_lab.artifacts.component_health",
            side_effect=[
                {"component": "beads", "status": "healthy"},
                {"component": "openspec", "status": "unhealthy", "reason": "timeout"},
                {"component": "codebase-memory", "status": "healthy"},
            ],
        ) as health:
            code, output = self.run_cli(["components", "health"])
        self.assertEqual(code, 1)
        self.assertEqual([item["status"] for item in json.loads(output)], [
            "healthy", "unhealthy", "healthy",
        ])
        self.assertEqual(health.call_count, 3)

    def test_components_health_accepts_one_named_component(self):
        with patch(
            "mcp_lab.artifacts.component_health",
            return_value={"component": "beads", "status": "healthy"},
        ) as health:
            code, output = self.run_cli(["components", "health", "beads"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), [{"component": "beads", "status": "healthy"}])
        health.assert_called_once()

    def test_components_activate_requires_and_forwards_confirmation(self):
        result = {"component": "beads", "expected_version": "1.3.4", "status": "healthy"}
        with patch("mcp_lab.artifacts.activate_component", return_value=result) as activate:
            code, output = self.run_cli([
                "components", "activate", "beads", "1.3.4", "--confirm",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), result)
        activate.assert_called_once_with(
            ROOT, "beads", "1.3.4", confirm=True, manifest_path=ROOT / "versions" / "components.lock.json"
        )

    def test_components_install_can_stage_a_catalogued_version(self):
        binary = ROOT / ".state/components/beads/1.3.3/linux_amd64/bin/bd"
        with patch("mcp_lab.artifacts.install_component", return_value=binary) as install:
            code, output = self.run_cli(["components", "install", "beads", "--version", "1.3.3"])
        self.assertEqual(code, 0)
        self.assertIn("not activated", output)
        install.assert_called_once_with(
            ROOT, "beads", manifest_path=ROOT / "versions" / "components.lock.json", version="1.3.3"
        )

    def test_documents_cli_uses_the_same_explicit_read_only_service(self):
        with tempfile.TemporaryDirectory() as collection, tempfile.TemporaryDirectory() as state_dir:
            root = Path(collection)
            (root / "notes.md").write_text("local document body\n", encoding="utf-8")
            environment = {
                "MCP_LAB_ROOT": str(ROOT),
                "MCP_LAB_STATE_DIR": state_dir,
                "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": json.dumps({"personal": str(root)}),
                "MCP_LAB_DOCUMENT_COLLECTIONS_BASE": "",
            }
            with patch.dict(os.environ, environment, clear=False):
                listed = StringIO()
                with redirect_stdout(listed):
                    self.assertEqual(main(["documents", "collections"]), 0)
                self.assertEqual(json.loads(listed.getvalue()), ["personal"])
                metadata = StringIO()
                with redirect_stdout(metadata):
                    self.assertEqual(main(["documents", "list", "personal"]), 0)
                self.assertEqual(json.loads(metadata.getvalue())["entries"][0]["name"], "notes.md")
                body = StringIO()
                with redirect_stdout(body):
                    self.assertEqual(main(["documents", "read", "personal", "notes.md"]), 0)
                self.assertEqual(body.getvalue(), "local document body\n")

    def test_documents_cli_dispatches_to_the_shared_service(self):
        with patch("mcp_lab.documents.list_collections", return_value=["personal"]) as list_collections:
            code, output = self.run_cli(["documents", "collections"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), ["personal"])
        list_collections.assert_called_once_with()

        metadata = {"collection_id": "personal", "path": "", "entries": [], "truncated": False}
        with patch("mcp_lab.documents.list_documents", return_value=metadata) as list_documents:
            code, output = self.run_cli(["documents", "list", "personal"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), metadata)
        list_documents.assert_called_once_with("personal", "")

        with patch("mcp_lab.documents.read_document", return_value={"content": "local document body\n"}) as read_document:
            code, output = self.run_cli(["documents", "read", "personal", "notes.md"])
        self.assertEqual(code, 0)
        self.assertEqual(output, "local document body\n")
        read_document.assert_called_once_with("personal", "notes.md")

    def test_workspace_add_and_list_use_mcp_lab_registry(self):
        with tempfile.TemporaryDirectory() as state_dir, tempfile.TemporaryDirectory() as workspace:
            environment = {
                "MCP_LAB_ROOT": str(ROOT),
                "MCP_LAB_STATE_DIR": state_dir,
            }
            with patch.dict(os.environ, environment, clear=False):
                add_output = StringIO()
                with redirect_stdout(add_output):
                    add_code = main(["workspace", "add", "example", workspace])
                added = json.loads(add_output.getvalue())

                list_output = StringIO()
                with redirect_stdout(list_output):
                    list_code = main(["workspace", "list"])
                listed = json.loads(list_output.getvalue())

            self.assertEqual(add_code, 0)
            self.assertEqual(list_code, 0)
            self.assertEqual(added["name"], "example")
            self.assertEqual(added["path"], str(Path(workspace).resolve()))
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["id"], added["id"])

    def test_workspace_remove_defaults_to_preview_and_requires_name_for_metadata_only_removal(self):
        from mcp_lab.state import get_workspace

        with tempfile.TemporaryDirectory() as state_dir, tempfile.TemporaryDirectory() as workspace:
            environment = {"MCP_LAB_ROOT": str(ROOT), "MCP_LAB_STATE_DIR": state_dir}
            with patch.dict(os.environ, environment, clear=False):
                add_output = StringIO()
                with redirect_stdout(add_output):
                    self.assertEqual(main(["workspace", "add", "example", workspace]), 0)
                added = json.loads(add_output.getvalue())
                preview_output = StringIO()
                with redirect_stdout(preview_output):
                    self.assertEqual(main(["workspace", "remove", added["id"]]), 0)
                preview = json.loads(preview_output.getvalue())
                self.assertTrue(preview["can_unregister"])
                self.assertIsNotNone(get_workspace(added["id"]))
                self.assertTrue(Path(workspace).is_dir())

                remove_output = StringIO()
                with redirect_stdout(remove_output):
                    self.assertEqual(main([
                        "workspace", "remove", added["id"], "--confirm-name", "example",
                    ]), 0)
                result = json.loads(remove_output.getvalue())
                self.assertTrue(result["removed"])
                self.assertEqual(get_workspace(added["id"]), None)
                self.assertTrue(Path(workspace).is_dir())

    def test_workspace_remove_unknown_preview_is_structured_not_found(self):
        code, output = self.run_cli(["workspace", "remove", "missing"])
        self.assertEqual(code, 2)
        self.assertFalse(json.loads(output)["found"])

    def test_workspace_list_does_not_probe_component_manifest(self):
        with patch.object(Path, "is_file", autospec=True) as is_file:
            code, output = self.run_cli(["workspace", "list"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), [])
        is_file.assert_not_called()

    def test_status_import_does_not_load_installer_io_modules(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = os.environ.copy()
            environment.update({
                "PYTHONPATH": str(ROOT / "src"),
                "MCP_LAB_STATE_DIR": temporary,
            })
            script = (
                "import sys; import mcp_lab.status; "
                "forbidden = {'shutil', 'tarfile', 'tempfile', 'urllib.request'}; "
                "loaded = forbidden & set(sys.modules); "
                "assert not loaded, loaded"
            )
            completed = subprocess.run(
                [sys.executable, "-S", "-c", script],
                cwd=ROOT,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)


    def test_cli_status_does_not_import_codebase_adapter(self):
        with tempfile.TemporaryDirectory() as state_dir:
            environment = os.environ.copy()
            environment.update({
                "PYTHONPATH": str(ROOT / "src"),
                "MCP_LAB_ROOT": str(ROOT),
                "MCP_LAB_STATE_DIR": state_dir,
            })
            script = (
                "import sys; from mcp_lab.cli import main; "
                "result = main(['status']); "
                "assert 'mcp_lab.codebase' not in sys.modules; "
                "assert 'mcp_lab.openspec' not in sys.modules; "
                "assert 'mcp_lab.server' not in sys.modules; "
                "raise SystemExit(result)"
            )
            completed = subprocess.run(
                [sys.executable, "-c", script],
                cwd=ROOT,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_status_returns_failure_when_local_state_is_unavailable(self):
        output = StringIO()
        with patch("mcp_lab.status.active_deployment_env", return_value=None), patch("mcp_lab.state.registry_status_counts", side_effect=PermissionError("private state")):
            with redirect_stdout(output):
                code = main(["status"])
        payload = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(payload["state_status"], "unavailable")

    def test_codebase_index_uses_registered_workspace_id_and_coverage(self):
        workspace_id = "registered-workspace-id"
        receipt = {"schema_version": 1, "git_head_sha": "a" * 40}
        with patch("mcp_lab.codebase.index_workspace", return_value=receipt) as index:
            code, output = self.run_cli([
                "codebase", "index", workspace_id,
                "--mode", "full", "--coverage-path", "src/main.py",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), {"status": "indexed", "receipt": receipt})
        index.assert_called_once_with(
            ROOT, workspace_id, mode="full", coverage_paths=("src/main.py",)
        )

    def test_codebase_status_requires_fresh_receipt_and_coverage(self):
        workspace_id = "registered-workspace-id"
        stale = {"status": "stale", "fresh": False, "reasons": ["git_revision_mismatch"]}
        with patch("mcp_lab.codebase.index_status", return_value=stale):
            code, output = self.run_cli([
                "codebase", "status", workspace_id,
                "--coverage-path", "src/mcp_lab/components.py", "--require-fresh",
            ])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output), stale)

    def test_codebase_require_fresh_needs_a_coverage_path(self):
        stderr = StringIO()
        with redirect_stderr(stderr):
            code = main(["codebase", "status", "registered-workspace-id", "--require-fresh"])
        self.assertEqual(code, 2)
        self.assertIn("--require-fresh needs at least one --coverage-path", stderr.getvalue())

    def test_server_run_starts_canonical_stdio_server(self):
        server = Mock()
        with patch("mcp_lab.server.create_server", return_value=server):
            code = main(["server", "run"])
        self.assertEqual(code, 0)
        server.run.assert_called_once_with(transport="stdio")

    def test_importing_cli_does_not_import_command_adapters(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(ROOT / "src")
            environment["MCP_LAB_STATE_DIR"] = str(Path(temporary) / "state")
            script = (
                "import sys; import mcp_lab.cli; "
                "forbidden = {'mcp_lab.server', 'mcp_lab.artifacts', 'mcp_lab.codebase', "
                "'mcp_lab.state', 'mcp_lab.status', 'mcp_lab.openspec'}; "
                "assert not (forbidden & set(sys.modules)), forbidden & set(sys.modules)"
            )
            completed = subprocess.run(
                [sys.executable, "-c", script],
                cwd=ROOT,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_workspace_list_does_not_import_artifact_or_server_adapters(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = os.environ.copy()
            environment.update({
                "PYTHONPATH": str(ROOT / "src"),
                "MCP_LAB_ROOT": str(ROOT),
                "MCP_LAB_STATE_DIR": temporary,
            })
            script = (
                "import sys; from mcp_lab.cli import main; "
                "result = main(['workspace', 'list']); "
                "assert 'mcp_lab.artifacts' not in sys.modules; "
                "assert 'mcp_lab.server' not in sys.modules; "
                "assert 'mcp_lab.codebase' not in sys.modules; "
                "assert 'mcp_lab.openspec' not in sys.modules; "
                "raise SystemExit(result)"
            )
            completed = subprocess.run(
                [sys.executable, "-c", script],
                cwd=ROOT,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_version_option_reports_installed_version(self):
        from mcp_lab import __version__

        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            main(["--version"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn(__version__, output.getvalue())

    def test_launcher_version_probe_skips_subcommands_and_matches_full_parser(self):
        probe, full = StringIO(), StringIO()
        with (
            patch.object(sys, "argv", ["mcp-lab", "--version"]),
            patch("argparse.ArgumentParser.add_subparsers", side_effect=AssertionError),
            redirect_stdout(probe),
            self.assertRaises(SystemExit) as fast_exit,
        ):
            main()
        with redirect_stdout(full), self.assertRaises(SystemExit) as full_exit:
            main(["--root", str(ROOT), "--version"])
        self.assertEqual(fast_exit.exception.code, 0)
        self.assertEqual(full_exit.exception.code, 0)
        self.assertEqual(probe.getvalue(), full.getvalue())

    def test_package_version_matches_the_project_metadata(self):
        import tomllib
        from mcp_lab import __version__

        metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(__version__, metadata["project"]["version"])

    def test_mutating_component_commands_require_a_project_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for arguments in (
                ["components", "install", "beads"],
                ["bootstrap", "--profile", "developer"],
            ):
                stderr = StringIO()
                with (
                    patch.dict(os.environ, {}, clear=True),
                    patch("mcp_lab.cli.Path.cwd", return_value=root),
                    redirect_stderr(stderr),
                ):
                    result = main(arguments)
                self.assertEqual(result, 2)
                self.assertIn("requires an MCP Lab checkout or an explicit --root", stderr.getvalue())
                self.assertFalse((root / ".state").exists())



class _StubAdapter:
    provider = "docker"

    def execute(self, target, operation_id, arguments):
        return {"ok": True, "operation_id": operation_id}

    def reconcile(self, target, operation_id, arguments):
        return {"effect_observed": True}


class InfraControlPlaneCLITests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = str(Path(self.temporary.name) / "state")
        environment = patch.dict(
            os.environ,
            {"MCP_LAB_ROOT": str(ROOT), "MCP_LAB_STATE_DIR": self.state},
            clear=False,
        )
        environment.start()
        self.addCleanup(environment.stop)
        import mcp_lab.infrastructure_control as control

        self._previous = control._ADAPTERS.get("docker")
        control._ADAPTERS["docker"] = _StubAdapter()
        self.addCleanup(lambda: control._ADAPTERS.__setitem__("docker", self._previous) if self._previous else control._ADAPTERS.pop("docker", None))

    def run_cli(self, arguments):
        output = StringIO()
        with patch.dict(
            os.environ,
            {"MCP_LAB_ROOT": str(ROOT), "MCP_LAB_STATE_DIR": self.state},
            clear=False,
        ), redirect_stdout(output):
            code = main(arguments)
        return code, output.getvalue()

    def _register_target(self):
        from mcp_lab.infrastructure_state import register_target, set_target_permissions

        target = register_target("docker host", "docker", "local", privilege_level="rootless")
        return set_target_permissions(
            target.id, ["docker.inventory", "docker.container.stop", "docker.container.remove"]
        )

    def test_targets_lists_registered_targets(self):
        target = self._register_target()
        code, output = self.run_cli(["infra", "targets"])
        payload = json.loads(output)
        self.assertEqual(code, 0)
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["id"], target.id)

    def test_policy_evaluates_without_executing(self):
        target = self._register_target()
        code, output = self.run_cli(
            ["infra", "policy", target.id, "docker.inventory", "--arguments", "{}"]
        )
        payload = json.loads(output)
        self.assertEqual(code, 0)
        self.assertTrue(payload["allowed"])

    def test_plan_confirm_execute_flow_uses_shared_service(self):
        target = self._register_target()
        _, plan_out = self.run_cli(
            ["infra", "plan", target.id, "docker.container.stop", "--arguments",
             json.dumps({"container_id": "a" * 64}), "--key", "cli-flow-0001"]
        )
        plan = json.loads(plan_out)
        self.assertEqual(plan["status"], "confirmed")
        self.assertIsNone(plan["confirmation_token"])

        _, exec_out = self.run_cli(["infra", "execute", plan["id"]])
        result = json.loads(exec_out)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["result"]["operation_id"], "docker.container.stop")

    def test_destructive_plan_requires_confirm_then_executes(self):
        target = self._register_target()
        _, plan_out = self.run_cli(
            ["infra", "plan", target.id, "docker.container.remove", "--arguments",
             json.dumps({"container_id": "b" * 64}), "--key", "cli-confirm-0001"]
        )
        plan = json.loads(plan_out)
        self.assertEqual(plan["status"], "planned")
        self.assertTrue(plan["requires_confirmation"])
        token = plan["confirmation_token"]

        _, confirm_out = self.run_cli(["infra", "confirm", plan["id"], "--token", token])
        self.assertEqual(json.loads(confirm_out)["status"], "confirmed")

        _, exec_out = self.run_cli(["infra", "execute", plan["id"]])
        self.assertEqual(json.loads(exec_out)["status"], "completed")

    def test_reconcile_reports_no_orphans_on_fresh_state(self):
        self._register_target()
        code, output = self.run_cli(["infra", "reconcile"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), [])

if __name__ == "__main__":
    unittest.main()
