from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import deploy
from mcp_lab._process import ProcessResult

ROOT = Path(__file__).resolve().parents[1]


def result(returncode: int = 0, stdout: str = "", stderr: str = "") -> ProcessResult:
    return ProcessResult(returncode=returncode, stdout=stdout, stderr=stderr)


class LauncherTests(unittest.TestCase):
    def run_launcher(self, *, skip_entrypoint: bool = False, override: bool = True,
                     runtime: str = "missing"):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "checkout with spaces"
            root.mkdir()
            launcher = root / "mcp-lab"
            launcher.write_bytes((ROOT / "mcp-lab").read_bytes())
            (root / "pyproject.toml").write_text('[tool.uv]\nrequired-version = "==0.13.16"\n')
            fake_bin = root / "bin"
            fake_bin.mkdir()
            uv = fake_bin / "uv"
            uv.write_text(
                '#!/bin/sh\n'
                'set -eu\n'
                ': > uv-ran\n'
                'if [ "$1" = "--version" ]; then echo "uv 0.13.16"; exit 0; fi\n'
                'test "$1" = sync\n'
                'test "$SKIP_ENTRYPOINT" != 1 || exit 0\n'
                'mkdir -p "$UV_PROJECT_ENVIRONMENT/bin"\n'
                'printf "#!/bin/sh\\necho launcher-ok\\n" > "$UV_PROJECT_ENVIRONMENT/bin/mcp-lab"\n'
                'chmod +x "$UV_PROJECT_ENVIRONMENT/bin/mcp-lab"\n'
            )
            uv.chmod(0o755)
            external = Path(temp) / "unrelated-venv"
            data = Path(temp) / "local data"
            env = dict(os.environ, PATH=str(fake_bin) + os.pathsep + os.environ["PATH"],
                       UV_PROJECT_ENVIRONMENT=str(external), XDG_DATA_HOME=str(data),
                       SKIP_ENTRYPOINT="1" if skip_entrypoint else "0")
            if override:
                expected = Path(temp) / "venv"
                env["MCP_LAB_VENV"] = str(expected)
                checksum = fake_bin / "cksum"
                checksum.write_text("#!/bin/sh\n: > checksum-ran\n")
                checksum.chmod(0o755)
            else:
                env.pop("MCP_LAB_VENV", None)
                key = subprocess.check_output(["cksum"], input=os.fsencode(root)).split()[0].decode()
                expected = data / "mcp-lab" / "venv" / f"{root.name}-{key}"
            if runtime in {"link", "dangling"}:
                expected.parent.mkdir(parents=True, exist_ok=True)
                expected.symlink_to(Path(temp) / "target", target_is_directory=True)
                if runtime == "link":
                    expected.readlink().mkdir()
            if runtime not in {"missing", "dangling"}:
                (expected / "bin").mkdir(parents=True)
                (expected / "keep").write_text("user data")
                if runtime in {"working", "broken"}:
                    cli = expected / "bin/mcp-lab"
                    cli.write_text("#!/bin/sh\n" + ("echo existing-$1\n" if runtime == "working" else "exit 1\n"))
                    cli.chmod(0o755)
            run = subprocess.run(
                ["/bin/sh", str(launcher), "doctor"],
                cwd=temp, env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertFalse(external.exists())
            self.assertFalse((root / "checksum-ran").exists())
            if runtime != "missing":
                self.assertFalse((root / "uv-ran").exists())
                if runtime in {"link", "dangling"}:
                    self.assertEqual(expected.readlink(), Path(temp) / "target")
                if runtime == "dangling":
                    self.assertFalse(expected.exists())
                else:
                    self.assertEqual((expected / "keep").read_text(), "user data")
            elif not skip_entrypoint:
                self.assertTrue((expected / "bin/mcp-lab").is_file(), run.stderr)
            return run

    def test_existing_runtime_is_never_replaced_on_failed_probe(self):
        for override in (True, False):
            for runtime in ("unmarked", "broken", "link", "dangling"):
                with self.subTest(override=override, runtime=runtime):
                    run = self.run_launcher(override=override, runtime=runtime)
                    self.assertEqual(run.returncode, 1, run.stderr)
                    self.assertIn("leaving it untouched", run.stderr)
                    self.assertIn("MCP_LAB_VENV", run.stderr)

    def test_working_runtime_is_reused_without_uv(self):
        for override in (True, False):
            with self.subTest(override=override):
                run = self.run_launcher(override=override, runtime="working")
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(run.stdout.strip(), "existing-doctor")

    def test_bootstrap_ignores_external_project_environment(self):
        run = self.run_launcher()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "launcher-ok")

    def test_default_runtime_keeps_the_checkout_name_and_checksum(self):
        run = self.run_launcher(override=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "launcher-ok")

    def test_bootstrap_reports_missing_entrypoint_after_successful_sync(self):
        run = self.run_launcher(skip_entrypoint=True)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("uv sync did not produce a working", run.stderr)


class DeployTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name)
        (self.root / ".env.example").write_text(
            "MCP_LAB_IMAGE=mcp-lab:local\nMCP_LAB_STATE_ROOT=/var/lib/mcp-lab/.state\nMCP_LAB_DOCKER_GID=0\n",
            encoding="utf-8",
        )

    def test_read_env_parses_quotes_comments_and_blank_lines(self) -> None:
        (self.root / ".env").write_text(
            "# comment\n\nMCP_LAB_IMAGE='mcp-lab:local'\nMCP_LAB_DOCKER_GID=\"999\"\nBARE=value\n",
            encoding="utf-8",
        )
        self.assertEqual(
            deploy.read_env(self.root),
            {"MCP_LAB_IMAGE": "mcp-lab:local", "MCP_LAB_DOCKER_GID": "999", "BARE": "value"},
        )

    def test_write_env_values_creates_from_example_and_upserts_idempotently(self) -> None:
        deploy.write_env_values(self.root, {"MCP_LAB_DOCKER_GID": "999", "MCP_LAB_GIT_SHA": "abc123"})
        first = (self.root / ".env").read_text(encoding="utf-8")
        deploy.write_env_values(self.root, {"MCP_LAB_DOCKER_GID": "999", "MCP_LAB_GIT_SHA": "abc123"})
        self.assertEqual(first, (self.root / ".env").read_text(encoding="utf-8"))
        values = deploy.read_env(self.root)
        self.assertEqual(values["MCP_LAB_DOCKER_GID"], "999")
        self.assertEqual(values["MCP_LAB_GIT_SHA"], "abc123")
        self.assertEqual(values["MCP_LAB_IMAGE"], "mcp-lab:local")

    def test_invocation_state_root_honours_explicit_runtime_state(self) -> None:
        """An unrelated deployment must not hijack a hermetic invocation."""
        with tempfile.TemporaryDirectory() as runtime_state:
            runtime = Path(runtime_state)
            (self.root / ".env").write_text("MCP_LAB_STATE_ROOT=/var/lib/mcp-lab/.state\n", encoding="utf-8")
            with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(runtime)}):
                self.assertEqual(deploy.invocation_state_root(self.root), runtime)
                self.assertEqual(deploy.state_root_from_env(self.root), Path("/var/lib/mcp-lab/.state"))
                self.assertFalse(
                    deploy.container_owned_state(self.root, state_dir=deploy.invocation_state_root(self.root)),
                )

    def test_invocation_state_root_falls_back_to_the_deployment_root(self) -> None:
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": ""}):
            self.assertEqual(
                deploy.invocation_state_root(self.root), Path("/var/lib/mcp-lab/.state"),
            )

    def test_invocation_state_root_rejects_a_relative_runtime_state(self) -> None:
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": "relative/state"}):
            with self.assertRaisesRegex(ValueError, "must be an absolute path"):
                deploy.invocation_state_root(self.root)

    def test_container_owned_state_can_target_the_invocation_registry(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deployment_root = root / "deployment"
            registry = deployment_root / "registry"
            registry.mkdir(parents=True)
            real_uid = os.getuid()
            with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(registry)}), \
                 patch("mcp_lab.deploy.os.getuid", return_value=real_uid + 1):
                self.assertTrue(
                    deploy.container_owned_state(root, state_dir=deploy.invocation_state_root(root)),
                )
            with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(registry)}), \
                 patch("mcp_lab.deploy.os.getuid", return_value=real_uid):
                self.assertFalse(
                    deploy.container_owned_state(root, state_dir=deploy.invocation_state_root(root)),
                )

    def test_detect_docker_identity_honours_docker_host(self) -> None:
        with patch.dict(os.environ, {"DOCKER_HOST": "unix:///run/user/1000/docker.sock"}):
            socket_path, _ = deploy.detect_docker_identity()
        self.assertEqual(socket_path, "/run/user/1000/docker.sock")

    def test_require_docker_reports_missing_cli(self) -> None:
        with patch("mcp_lab.deploy.shutil.which", return_value=None):
            with self.assertRaisesRegex(deploy.DeployError, "Docker Engine is not installed"):
                deploy.require_docker(self.root)

    def test_require_docker_reports_unreachable_daemon(self) -> None:
        with patch("mcp_lab.deploy.shutil.which", return_value="/usr/bin/docker"), \
             patch("mcp_lab.deploy._run", return_value=result(1, stderr="Cannot connect")):
            with self.assertRaisesRegex(deploy.DeployError, "daemon is not reachable"):
                deploy.require_docker(self.root)

    def test_ensure_state_root_rejects_relative_path(self) -> None:
        (self.root / ".env").write_text("MCP_LAB_STATE_ROOT=relative/path\n", encoding="utf-8")
        with self.assertRaisesRegex(deploy.DeployError, "absolute path"):
            deploy.ensure_state_root(self.root)

    def test_ensure_state_root_creates_missing_root_with_sudo(self) -> None:
        state = self.root / "state"
        (self.root / ".env").write_text(f"MCP_LAB_STATE_ROOT={state}\n", encoding="utf-8")
        calls: list[list[str]] = []

        def fake_run(_root, argv, *, timeout, check=True):
            calls.append(list(argv))
            if "mkdir" in argv:
                state.mkdir(parents=True)
            return result()

        real_chmod = os.chmod

        def fake_chmod(path, mode, **kwargs):
            # Only the state root chmod must fail (no root); the atomic .env
            # write chmods its own temporary file and must succeed.
            if Path(path) == state:
                raise PermissionError
            return real_chmod(path, mode, **kwargs)

        with patch("mcp_lab.deploy.shutil.which", side_effect=lambda name: "/usr/bin/sudo" if name == "sudo" else None), \
             patch("mcp_lab.deploy._run", side_effect=fake_run), \
             patch("mcp_lab.deploy.os.chown", side_effect=PermissionError), \
             patch("mcp_lab.deploy.os.chmod", side_effect=fake_chmod):
            state_root, gid = deploy.ensure_state_root(self.root)
        self.assertEqual(state_root, state)
        self.assertEqual(gid, "65532")
        self.assertTrue(any("chown" in call for call in calls))
        self.assertTrue(any("chmod" in call for call in calls))
        self.assertEqual(deploy.read_env(self.root)["MCP_LAB_STATE_GID"], "65532")

    def test_ensure_state_root_creates_projects_catalog_via_sudo_when_state_root_not_user_writable(self) -> None:
        # A container-owned (or root-only mounted) state root leaves the
        # invoking user without write access; the projects catalog must then
        # be created through sudo so re-installation stays idempotent.
        state = self.root / "state"
        state.mkdir()
        state.chmod(0o555)
        (self.root / ".env").write_text(f"MCP_LAB_STATE_ROOT={state}\n", encoding="utf-8")
        calls: list[list[str]] = []

        real_chmod = os.chmod
        real_mkdir = os.mkdir

        def fake_run(_root, argv, *, timeout, check=True):
            calls.append(list(argv))
            if "mkdir" in argv:
                real_chmod(state, 0o755)  # sudo mkdir runs as root, not the test user
                real_mkdir(state / "projects", 0o755)
            return result()

        def fake_chmod(path, mode, **kwargs):
            if Path(path) == state:
                raise PermissionError
            return real_chmod(path, mode, **kwargs)

        with patch("mcp_lab.deploy.shutil.which", side_effect=lambda name: "/usr/bin/sudo" if name == "sudo" else None), \
             patch("mcp_lab.deploy._run", side_effect=fake_run), \
             patch("mcp_lab.deploy.os.chown", side_effect=PermissionError), \
             patch("mcp_lab.deploy.os.chmod", side_effect=fake_chmod):
            state_root, gid = deploy.ensure_state_root(self.root)
        self.assertEqual(state_root, state)
        self.assertEqual(gid, "65532")
        self.assertTrue((state / "projects").is_dir())
        self.assertTrue(any("chown" in call for call in calls))
        self.assertTrue(any("mkdir" in call for call in calls))
        self.assertEqual(deploy.read_env(self.root)["MCP_LAB_STATE_GID"], "65532")

    def test_ensure_state_root_falls_back_to_invoking_group_without_sudo(self) -> None:
        state = self.root / "state"
        state.mkdir()
        (self.root / ".env").write_text(f"MCP_LAB_STATE_ROOT={state}\n", encoding="utf-8")
        with patch("mcp_lab.deploy.shutil.which", return_value=None), \
             patch("mcp_lab.deploy.os.chown", side_effect=PermissionError), \
             patch("mcp_lab.deploy.os.chmod") as chmod:
            state_root, gid = deploy.ensure_state_root(self.root)
        self.assertEqual(state_root, state)
        self.assertEqual(gid, str(os.stat(state).st_gid))
        state_chmods = [c for c in chmod.call_args_list if c.args and c.args[0] == state]
        self.assertEqual(len(state_chmods), 1)
        self.assertEqual(state_chmods[0].args[1], 0o2770)
        self.assertEqual(deploy.read_env(self.root)["MCP_LAB_STATE_GID"], gid)

    def test_install_runs_the_full_sequence_and_writes_env(self) -> None:
        order: list[str] = []
        with patch("mcp_lab.deploy.check_platform"), \
             patch("mcp_lab.deploy.require_docker"), \
             patch("mcp_lab.deploy.detect_docker_identity", return_value=("/var/run/docker.sock", "999")), \
             patch("mcp_lab.deploy.git_sha", return_value="deadbeef"), \
             patch("mcp_lab.deploy.ensure_state_root", side_effect=lambda _root: order.append("state") or (Path("/var/lib/mcp-lab/.state"), "65532")), \
             patch("mcp_lab.deploy.build", side_effect=lambda _root: order.append("build")), \
             patch("mcp_lab.deploy.up", side_effect=lambda _root: order.append("up")), \
             patch("mcp_lab.deploy.wait_ready", side_effect=lambda _root: order.append("ready")), \
             patch("mcp_lab.deploy.smoke", side_effect=lambda _root: order.append("smoke") or [
                 {"id": "beads"}, {"id": "openspec"}, {"id": "codebase-memory"}, {"id": "superpowers"},
             ]):
            payload = deploy.install(self.root)
        self.assertEqual(order, ["state", "build", "up", "ready", "smoke"])
        self.assertEqual(payload["status"], "installed")
        self.assertEqual(payload["docker_gid"], "999")
        values = deploy.read_env(self.root)
        self.assertEqual(values["MCP_LAB_GIT_SHA"], "deadbeef")
        self.assertEqual(values["MCP_LAB_DOCKER_GID"], "999")

    def test_install_skip_build_reuses_the_image(self) -> None:
        with patch("mcp_lab.deploy.check_platform"), \
             patch("mcp_lab.deploy.require_docker"), \
             patch("mcp_lab.deploy.detect_docker_identity", return_value=("/var/run/docker.sock", "0")), \
             patch("mcp_lab.deploy.git_sha", return_value="unknown"), \
             patch("mcp_lab.deploy.ensure_state_root", return_value=(Path("/var/lib/mcp-lab/.state"), "65532")), \
             patch("mcp_lab.deploy.build") as build, \
             patch("mcp_lab.deploy.up"), \
             patch("mcp_lab.deploy.wait_ready"), \
             patch("mcp_lab.deploy.smoke", return_value=[{"id": x} for x in ("beads", "openspec", "codebase-memory", "superpowers")]):
            deploy.install(self.root, skip_build=True)
        build.assert_not_called()

    def test_uninstall_purge_requires_confirmation(self) -> None:
        with patch("mcp_lab.deploy.require_docker"), \
             patch("mcp_lab.deploy.compose") as compose:
            with self.assertRaisesRegex(deploy.DeployError, "--confirm"):
                deploy.uninstall(self.root, purge=True)
            compose.assert_not_called()

    def test_update_requires_the_update_script(self) -> None:
        with patch("mcp_lab.deploy.require_docker"):
            with self.assertRaisesRegex(deploy.DeployError, "compose-update.sh is missing"):
                deploy.update(self.root)

    def test_update_passes_expected_head_as_literal_argument(self) -> None:
        script = self.root / "scripts" / "compose-update.sh"
        script.parent.mkdir()
        script.touch()
        head = "a" * 40
        with patch("mcp_lab.deploy.require_docker"), \
             patch("mcp_lab.deploy._run", return_value=result()) as run:
            deploy.update(self.root, expected_head=head)
        self.assertEqual(run.call_args.args[1], ["bash", str(script), "--confirm", "--expected-head", head])

    def test_logs_builds_fixed_argv_without_a_shell(self) -> None:
        with patch("mcp_lab.deploy.require_docker"), \
             patch("mcp_lab.deploy._run", return_value=result()) as run:
            deploy.logs(self.root, "broker", 50, follow=False)
        argv = run.call_args.args[1]
        self.assertEqual(argv[:5], ["docker", "compose", "--project-directory", str(self.root), "logs"])
        self.assertIn("--tail", argv)
        self.assertIn("50", argv)
        self.assertIn("broker", argv)


if __name__ == "__main__":
    unittest.main()
