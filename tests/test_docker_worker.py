from __future__ import annotations

import ast
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import docker_worker
from mcp_lab._process import ProcessResult


class DockerWorkerLaunchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)

    def _launch(self, variables=None, **kwargs):
        captured = {}

        def fake_run(argv, **run_kwargs):
            captured["argv"] = list(argv)
            captured["run_kwargs"] = run_kwargs
            return ProcessResult(0, "", "")

        with (
            patch("mcp_lab.docker_worker.run_bounded_process", side_effect=fake_run),
            patch("mcp_lab.docker_worker.shutil.which", return_value="/usr/bin/docker"),
        ):
            result = docker_worker.launch(
                "fixture:latest", ["/usr/bin/true"], self.home, self.home, variables or {}, **kwargs
            )
        self.assertEqual(result.returncode, 0)
        return captured

    def test_default_memory_flag_comes_from_the_shared_budget(self):
        argv = self._launch()["argv"]
        self.assertIn(
            f"--memory={docker_worker.RUN_MEMORY_BYTES}",
            argv,
        )
        self.assertIn("--cpus=1", argv)
        self.assertIn("--pids-limit=64", argv)

    def test_individual_memory_budget_reaches_the_container_flags(self):
        argv = self._launch(memory_bytes=1024 * 1024 * 1024)["argv"]
        self.assertIn(
            f"--memory={1024 * 1024 * 1024}",
            argv,
        )

    def test_light_worker_has_no_hidden_memory_overhead(self):
        argv = self._launch(memory_bytes=128 * 1024 * 1024, cpus=0.125)["argv"]
        self.assertIn(f"--memory={128 * 1024 * 1024}", argv)
        self.assertIn("--cpus=0.125", argv)

    def test_scratch_ceiling_scales_with_worker_memory_budget(self):
        for memory, size in ((None, 1024), (128 * 1024**2, 1024),
                             (3 * 1024**3 + 512 * 1024, 3072)):
            with self.subTest(memory=memory):
                argv = self._launch(memory_bytes=memory)["argv"]
                self.assertEqual(
                    argv[argv.index("--tmpfs") + 1],
                    f"/tmp:rw,exec,nosuid,nodev,size={size}m",
                )
                self.assertIn("--network=none", argv)
                self.assertIn("--read-only", argv)
                self.assertIn("--cap-drop=ALL", argv)
                self.assertIn("--security-opt=no-new-privileges", argv)
                self.assertIn(f"--memory={memory or docker_worker.RUN_MEMORY_BYTES}", argv)

    def test_memory_below_one_mebibyte_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "at least 1 MiB"):
            self._launch(memory_bytes=512 * 1024)

    def test_individual_cpu_and_timeout_budgets_reach_the_container(self):
        captured = self._launch(cpus=2.5, timeout_seconds=60)
        argv = captured["argv"]
        self.assertIn("--cpus=2.5", argv)
        index = argv.index("/usr/bin/timeout")
        self.assertEqual(argv[index + 3], "45")
        self.assertEqual(captured["run_kwargs"]["timeout_seconds"], 60)

    def test_nonpositive_cpu_and_timeout_budgets_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "positive number"):
            self._launch(cpus=0)
        with self.assertRaisesRegex(ValueError, "positive integer"):
            self._launch(timeout_seconds=0)

    def test_nonfinite_cpu_budget_is_rejected_before_docker(self):
        for value in (float("nan"), float("inf"), float("-inf"), True):
            with self.subTest(value=value), patch("mcp_lab.docker_worker.shutil.which") as docker:
                with self.assertRaisesRegex(ValueError, "positive number"):
                    docker_worker.launch("fixture:latest", ["/usr/bin/true"], self.home, self.home, {}, cpus=value)
                docker.assert_not_called()

    def test_an_individual_pids_limit_reaches_the_container_flags(self):
        argv = self._launch(pids_limit=128)["argv"]
        self.assertIn("--pids-limit=128", argv)

    def test_a_nonpositive_pids_limit_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "pids limit"):
            self._launch(pids_limit=0)

    def test_rootful_worker_pins_the_explicit_host_user(self):
        argv = self._launch()["argv"]
        self.assertIn("--user", argv)
        index = argv.index("--user")
        self.assertEqual(argv[index + 1], f"{os.getuid()}:{os.getgid()}")

    def test_rootless_worker_runs_as_namespace_root(self):
        argv = self._launch(rootless=True)["argv"]
        index = argv.index("--user")
        self.assertEqual(argv[index + 1], "0:0")

    def test_rootless_worker_can_share_the_broker_sidecar_identity(self):
        argv = self._launch(rootless=True, rootless_user="65532:65532")["argv"]
        index = argv.index("--user")
        self.assertEqual(argv[index + 1], "65532:65532")

    def test_rootless_worker_adds_only_requested_supplementary_groups(self):
        argv = self._launch(
            rootless=True, rootless_user="65532:65532", rootless_groups=(0, 1234),
        )["argv"]
        groups = [argv[index + 1] for index, value in enumerate(argv[:-1]) if value == "--group-add"]
        self.assertEqual(groups, ["0", "1234"])

    def test_supplementary_groups_are_rejected_for_rootful_or_out_of_range(self):
        with self.assertRaisesRegex(ValueError, "require a rootless"):
            self._launch(rootless_groups=(0,))
        with self.assertRaisesRegex(ValueError, "supplementary groups"):
            self._launch(rootless=True, rootless_groups=(65536,))

    def test_rootless_worker_identity_must_be_a_bounded_numeric_pair(self):
        for value in ("65532", "65536:65532", "-1:0", "root:root", "1:2:3"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "numeric UID:GID pair"):
                    self._launch(rootless=True, rootless_user=value)

    def test_bootstrap_binds_checkout_and_state_to_disposable_paths(self):
        self.assertIn('os.environ["MCP_LAB_ROOT"] = "/tmp/work"', docker_worker._BOOT)
        self.assertIn('os.environ["MCP_LAB_STATE_DIR"] = "/tmp/mcp-lab-state"', docker_worker._BOOT)
        self.assertIn('Path(os.environ["MCP_LAB_STATE_DIR"]).mkdir', docker_worker._BOOT)

    def test_review_budget_and_check_file_are_forwarded_only_for_review_tasks(self):
        check_file = self.home / "check.json"
        check_file.write_text("[]", encoding="utf-8")
        variables = {"MCP_LAB_CHECK_FILE": str(check_file)}

        def options_for(captured):
            argv = captured["argv"]
            return argv[argv.index("run") + 1:argv.index("--entrypoint")]

        for timeout, expected in ((900, "885"), (None, "165")):
            with self.subTest(timeout=timeout):
                captured = self._launch(variables=variables, timeout_seconds=timeout)
                options = options_for(captured)
                self.assertIn("MCP_LAB_CHECK_FILE=/inputs/MCP_LAB_CHECK_FILE", options)
                self.assertIn(f"MCP_LAB_REVIEW_BUDGET_SECONDS={expected}", options)

        ordinary = options_for(self._launch())
        self.assertFalse(any(value.startswith("MCP_LAB_REVIEW_BUDGET_SECONDS=") for value in ordinary))

    def test_provided_inputs_dir_is_mounted_and_owned_by_the_caller(self):
        request = self.home / "request.txt"
        request.write_text("req", encoding="utf-8")
        inputs = self.home / "staging-inputs"
        argv = self._launch(
            variables={"MCP_LAB_REQUEST_FILE": str(request)}, inputs_dir=inputs
        )["argv"]
        self.assertIn(f"type=bind,source={inputs},target=/inputs,readonly", argv)
        self.assertTrue((inputs / "MCP_LAB_REQUEST_FILE").is_file())
        # The caller owns the lifecycle of a provided inputs directory.
        self.assertTrue(inputs.is_dir())

    def test_inputs_fallback_lives_under_home_and_is_cleaned_up(self):
        argv = self._launch()["argv"]
        mount = next(
            argument for argument in argv
            if argument.startswith("type=bind,source=")
            and argument.endswith(",target=/inputs,readonly")
        )
        source = Path(mount[len("type=bind,source="):-len(",target=/inputs,readonly")])
        self.assertTrue(source.is_relative_to(self.home))
        self.assertFalse(source.exists())


class DockerWorkerBootstrapTests(unittest.TestCase):
    @staticmethod
    def _source_ignore():
        tree = ast.parse(docker_worker._BOOT)
        function = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "skip_source_objects"
        )
        namespace = {}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<worker-bootstrap>", "exec"), namespace)
        return namespace["skip_source_objects"]

    def test_bootstrap_skips_only_local_runtime_entries_and_git_objects(self):
        ignore = self._source_ignore()
        private = {
            ".state", ".env", ".beads", ".beads.gate.lock",
            ".mcp-lab-rootless-broker.json", ".aws", ".venv", ".compose-update.lock",
        }
        names = private | {".git", ".env.example", ".gitignore", "src"}
        self.assertEqual(ignore("/source", names), private)
        self.assertEqual(ignore("/source/.git", ["objects", "refs", "config"]), {"objects"})
        self.assertEqual(ignore("/source/src", [".env", ".state", ".beads"]), set())

    def test_private_state_is_excluded_but_tracked_beads_files_are_restored(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "source"
            root.mkdir()
            beads = root / ".beads"
            beads.mkdir()
            (beads / "README.md").write_text("tracked README\n", encoding="utf-8")
            (beads / "config.yaml").write_text("issue-prefix: mcplab\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
            subprocess.run([
                "git", "-C", str(root), "-c", "user.name=Worker test",
                "-c", "user.email=worker-test@example.invalid", "commit", "-qm", "base",
            ], check=True)

            # The working tree may contain inaccessible local state alongside
            # tracked Beads metadata. The index remains the candidate authority.
            (beads / "config.yaml").write_text("local runtime override\n", encoding="utf-8")
            (beads / "private.db").write_text("private database contents\n", encoding="utf-8")
            os.chmod(beads, 0o700)
            (root / ".state").mkdir()
            (root / ".state" / "state.db").write_text("private state\n", encoding="utf-8")
            (root / ".env").write_text("PRIVATE_TOKEN=do-not-copy\n", encoding="utf-8")
            (root / ".beads.gate.lock").write_text("lock\n", encoding="utf-8")
            (root / ".aws").mkdir()
            (root / ".aws" / "credentials").write_text("secret\n", encoding="utf-8")
            (root / ".venv").mkdir()
            (root / ".venv" / "pyvenv.cfg").write_text("local env\n", encoding="utf-8")
            (root / ".mcp-lab-rootless-broker.json").write_text("private receipt\n", encoding="utf-8")
            (root / ".compose-update.lock").write_text("lock\n", encoding="utf-8")

            work = Path(temporary) / "work"
            source_ignore = self._source_ignore()

            def ignore(directory, names):
                if directory == str(root):
                    return source_ignore("/source", names)
                if directory == str(root / ".git"):
                    return source_ignore("/source/.git", names)
                return source_ignore(directory, names)

            shutil.copytree(root, work, symlinks=True, ignore=ignore)
            object_info = work / ".git" / "objects" / "info"
            object_info.mkdir(parents=True)
            (object_info / "alternates").write_text(
                str(root / ".git" / "objects") + "\n", encoding="utf-8",
            )
            tracked = subprocess.check_output([
                "git", "-C", str(work), "ls-files", "-z", "--", ".beads/",
            ]).split(b"\0")
            paths = [os.fsdecode(path) for path in tracked if path]
            self.assertEqual(paths, [".beads/README.md", ".beads/config.yaml"])
            if paths:
                subprocess.run([
                    "git", "-C", str(work), "checkout-index", "--force",
                    f"--prefix={work}/", "--", *paths,
                ], check=True, stdout=subprocess.DEVNULL)

            self.assertEqual((work / ".beads" / "config.yaml").read_text(), "issue-prefix: mcplab\n")
            self.assertEqual((work / ".beads" / "README.md").read_text(), "tracked README\n")
            for path in (
                ".beads/private.db", ".state", ".env", ".beads.gate.lock",
                ".aws", ".venv", ".mcp-lab-rootless-broker.json", ".compose-update.lock",
            ):
                self.assertFalse((work / path).exists(), path)
            status = subprocess.check_output(
                ["git", "-C", str(work), "status", "--porcelain", "--untracked-files=normal"],
                text=True,
            )
            self.assertEqual(status, "")

if __name__ == "__main__":
    unittest.main()
