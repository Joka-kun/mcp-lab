from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab._process import ProcessResult
from mcp_lab.infrastructure_compose import (
    ComposeAdapter,
    ComposeProjectError,
    get_compose_project,
    list_compose_projects,
    register_compose_project,
    resolve_compose_path,
    resolve_compose_project,
)
from tests.docker_probe import docker_daemon_available


class ComposeProjectRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root_path = Path(self.temporary.name)
        self.state = self.root_path / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.project_root = self.root_path / "webapp"
        self.project_root.mkdir()
        (self.project_root / "compose.yaml").write_text(
            "services:\n  web:\n    image: nginx:latest\n", encoding="utf-8"
        )

    def test_registers_canonical_root_and_file_set(self):
        project = register_compose_project("Web App", self.project_root, ["compose.yaml"])
        self.assertTrue(project.id)
        self.assertEqual(project.name, "Web App")
        self.assertEqual(project.files, ("compose.yaml",))
        self.assertEqual(project.root, str(self.project_root.resolve()))
        self.assertEqual(list_compose_projects(), [project])
        self.assertEqual(get_compose_project(project.id), project)
        resolved, root = resolve_compose_project(project.id)
        self.assertEqual(resolved, project)
        self.assertEqual(root, self.project_root.resolve())

    def test_root_must_be_an_existing_absolute_directory(self):
        with self.assertRaisesRegex(ComposeProjectError, "absolute"):
            register_compose_project("rel", "relative/path", ["compose.yaml"])
        with self.assertRaisesRegex(ComposeProjectError, "exist"):
            register_compose_project("missing", self.root_path / "nope", ["compose.yaml"])
        with self.assertRaisesRegex(ComposeProjectError, "directory"):
            register_compose_project("file", self.project_root / "compose.yaml", ["compose.yaml"])

    def test_duplicate_name_is_rejected(self):
        register_compose_project("Web App", self.project_root, ["compose.yaml"])
        with self.assertRaisesRegex(ComposeProjectError, "already registered"):
            register_compose_project("web app", self.project_root, ["compose.yaml"])

    def test_empty_and_invalid_file_sets_are_rejected(self):
        with self.assertRaisesRegex(ComposeProjectError, "at least one file"):
            register_compose_project("empty", self.project_root, [])
        with self.assertRaisesRegex(ComposeProjectError, "non-empty strings"):
            register_compose_project("bad", self.project_root, [""])
        with self.assertRaisesRegex(ComposeProjectError, "relative"):
            register_compose_project("abs", self.project_root, ["/etc/passwd"])

    def test_missing_file_is_rejected(self):
        with self.assertRaisesRegex(ComposeProjectError, "does not exist"):
            register_compose_project("ghost", self.project_root, ["compose.yaml", "ghost.yaml"])

    def test_traversal_file_is_rejected(self):
        outside = self.root_path / "outside.yaml"
        outside.write_text("services: {}\n", encoding="utf-8")
        with self.assertRaisesRegex(ComposeProjectError, "traverses"):
            register_compose_project("trav", self.project_root, ["../outside.yaml"])

    def test_symlink_escaping_root_is_rejected(self):
        outside = self.root_path / "outside.yaml"
        outside.write_text("services: {}\n", encoding="utf-8")
        link = self.project_root / "linked.yaml"
        link.symlink_to(outside)
        with self.assertRaisesRegex(ComposeProjectError, "outside the project root"):
            register_compose_project("link", self.project_root, ["linked.yaml"])

    def test_directory_entry_is_rejected(self):
        (self.project_root / "subdir").mkdir()
        with self.assertRaisesRegex(ComposeProjectError, "not a regular file"):
            register_compose_project("dir", self.project_root, ["subdir"])

    def test_external_include_is_rejected(self):
        (self.project_root / "compose.yaml").write_text(
            "include:\n  - ../shared/base.yaml\nservices:\n  web:\n    image: nginx\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ComposeProjectError, "outside the project root"):
            register_compose_project("inc", self.project_root, ["compose.yaml"])

    def test_internal_include_is_accepted(self):
        shared = self.project_root / "shared"
        shared.mkdir()
        (shared / "base.yaml").write_text("services: {}\n", encoding="utf-8")
        (self.project_root / "compose.yaml").write_text(
            "include:\n  - path: shared/base.yaml\nservices:\n  web:\n    image: nginx\n",
            encoding="utf-8",
        )
        project = register_compose_project("inc-ok", self.project_root, ["compose.yaml"])
        self.assertEqual(project.files, ("compose.yaml",))

    def test_resolve_compose_path_rejects_arbitrary_paths(self):
        register_compose_project("Web App", self.project_root, ["compose.yaml"])
        self.assertEqual(
            resolve_compose_path(self.project_root / "compose.yaml").name, "Web App"
        )
        with self.assertRaisesRegex(ComposeProjectError, "does not belong"):
            resolve_compose_path(self.root_path / "unregistered" / "compose.yaml")

    def test_resolve_unknown_project_is_rejected(self):
        with self.assertRaisesRegex(ComposeProjectError, "not registered"):
            resolve_compose_project("missing-id")


class _FakeRunner:
    """A bounded-runner stand-in that records argv and returns canned output."""

    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = ""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr
        self.calls: list[dict] = []

    def __call__(self, argv, *, cwd, environment, timeout_seconds, max_total_output_bytes):
        self.calls.append({"argv": list(argv), "cwd": str(cwd), "environment": environment})
        return ProcessResult(returncode=self.returncode, stdout=self.stdout, stderr=self.stderr)


class ComposeAdapterUnitTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root_path = Path(self.temporary.name)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(self.root_path / "state")}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.project_root = self.root_path / "webapp"
        self.project_root.mkdir()
        (self.project_root / "compose.yaml").write_text(
            "services:\n  web:\n    image: alpine:latest\n    command: sleep 300\n",
            encoding="utf-8",
        )
        self.project = register_compose_project("Web App", self.project_root, ["compose.yaml"])

    def _adapter(self, runner):
        return ComposeAdapter(executable="/usr/bin/docker", runner=runner)

    def test_config_preview_builds_fixed_argv_and_returns_config(self):
        runner = _FakeRunner(stdout="services:\n  web:\n    image: alpine:latest\n")
        result = self._adapter(runner).execute(None, "compose.config", {"project": self.project.id})
        self.assertIn("web", result["config"])
        self.assertEqual(result["operation_id"], "compose.config")
        call = runner.calls[0]
        self.assertEqual(call["argv"], ["/usr/bin/docker", "compose", "-f", "compose.yaml", "config"])
        self.assertEqual(call["cwd"], str(self.project_root.resolve()))

    def test_environment_uses_the_same_restricted_policy(self):
        runner = _FakeRunner(stdout="services: {}")
        with patch.dict(os.environ, {"DOCKER_CONFIG": "/absolute/config",
                                     "SSH_AUTH_SOCK": "/tmp/agent",
                                     "UNRELATED_TOKEN": "fixture"}):
            self._adapter(runner).execute(None, "compose.config", {"project": self.project.id})
        self.assertEqual(runner.calls[0]["environment"], {
            "PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(Path.home()),
            "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "DOCKER_CONFIG": "/absolute/config",
        })

    def test_ps_parses_service_records(self):
        runner = _FakeRunner(
            stdout='[{"Service":"web","Name":"webapp-web-1","State":"running","Health":""}]'
        )
        result = self._adapter(runner).execute(None, "compose.ps", {"project": self.project.id})
        self.assertEqual(result["service_count"], 1)
        self.assertEqual(result["services"][0]["service"], "web")
        self.assertEqual(result["services"][0]["state"], "running")

    def test_lifecycle_operation_returns_ok(self):
        runner = _FakeRunner(stdout="")
        result = self._adapter(runner).execute(None, "compose.up", {"project": self.project.id})
        self.assertTrue(result["ok"])
        self.assertIn("up", runner.calls[0]["argv"])

    def test_nonzero_exit_raises(self):
        runner = _FakeRunner(stdout="", returncode=1, stderr="boom")
        with self.assertRaisesRegex(ComposeProjectError, "boom"):
            self._adapter(runner).execute(None, "compose.up", {"project": self.project.id})

    def test_unregistered_project_raises(self):
        runner = _FakeRunner(stdout="")
        with self.assertRaisesRegex(ComposeProjectError, "not registered"):
            self._adapter(runner).execute(None, "compose.up", {"project": "missing"})

    def test_multiple_files_appear_in_argv(self):
        (self.project_root / "override.yaml").write_text("services: {}\n", encoding="utf-8")
        project = register_compose_project("Multi", self.project_root, ["compose.yaml", "override.yaml"])
        runner = _FakeRunner(stdout="")
        self._adapter(runner).execute(None, "compose.up", {"project": project.id})
        argv = runner.calls[0]["argv"]
        self.assertEqual(argv.count("-f"), 2)
        self.assertIn("compose.yaml", argv)
        self.assertIn("override.yaml", argv)

    def test_snapshot_returns_config_recovery_artifact(self):
        (self.project_root / "override.yaml").write_text("services: {}\n", encoding="utf-8")
        project = register_compose_project("Multi Snapshot", self.project_root, ["compose.yaml", "override.yaml"])
        runner = _FakeRunner(stdout="services:\n  web: {}\n")
        adapter = self._adapter(runner)
        snapshot = adapter.snapshot(None, project.id)
        config = adapter.execute(None, "compose.config", {"project": project.id})
        self.assertEqual(snapshot, {"project": project.id, "config": config["config"]})
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(runner.calls[0], runner.calls[1])
        self.assertEqual(runner.calls[0]["argv"], [
            "/usr/bin/docker", "compose", "-f", "compose.yaml", "-f", "override.yaml", "config",
        ])


@unittest.skipUnless(docker_daemon_available(), "docker CLI or daemon is not available")
class ComposeAdapterIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root_path = Path(self.temporary.name)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(self.root_path / "state")}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        patcher = patch.dict(os.environ, {"HOME": self.temporary.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.project_root = self.root_path / "iso-project"
        self.project_root.mkdir()
        (self.project_root / "compose.yaml").write_text(
            "services:\n  idle:\n    image: alpine:latest\n    command: sleep 300\n",
            encoding="utf-8",
        )
        self.project = register_compose_project("Iso", self.project_root, ["compose.yaml"])
        self.adapter = ComposeAdapter(executable=shutil.which("docker"))
        self.cleaned_up = False

    def tearDown(self):
        if not self.cleaned_up:
            import subprocess

            subprocess.run(
                [shutil.which("docker"), "compose", "-f", "compose.yaml", "down"],
                cwd=self.project_root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )

    def test_config_up_ps_down_cycle_on_isolated_project(self):
        config = self.adapter.execute(None, "compose.config", {"project": self.project.id})
        self.assertIn("idle", config["config"])

        up = self.adapter.execute(None, "compose.up", {"project": self.project.id})
        self.assertTrue(up["ok"])

        ps = self.adapter.execute(None, "compose.ps", {"project": self.project.id})
        services = {item["service"]: item for item in ps["services"]}
        self.assertIn("idle", services)
        self.assertEqual(services["idle"]["state"], "running")

        down = self.adapter.execute(None, "compose.down", {"project": self.project.id})
        self.assertTrue(down["ok"])
        self.cleaned_up = True

if __name__ == "__main__":
    unittest.main()