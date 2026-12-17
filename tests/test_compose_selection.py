import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests import test_compose_update_rollback as rollback


class ComposeSelectionTests(unittest.TestCase):
    def test_core_starts_queue_worker_with_exec_argv_and_automatic_capacity(self):
        compose = (Path(__file__).resolve().parents[1] / "compose.yaml").read_text()
        core = compose.split("  broker:\n", 1)[0]
        broker = compose.split("  broker:\n", 1)[1]
        self.assertIn("    init: true\n", core)
        self.assertIn("    init: true\n", broker)

        self.assertIn('command: ["workflow", "worker", "--jobs", "0"]', core)
        self.assertNotIn("--pull-beads", core)
        self.assertIn("restart: unless-stopped", core)
        self.assertIn("stdin_open: true", core)
        self.assertIn("tty: false", core)
        self.assertIn("read_only: true", core)
        self.assertIn("network_mode: none", core)
        self.assertIn("cap_drop: [ALL]", core)
        self.assertIn("security_opt: [no-new-privileges:true]", core)
        self.assertNotIn("privileged:", core)
        self.assertNotIn("cap_add:", core)

    def test_persistent_compose_selection_must_work_outside_checkout(self):
        with tempfile.TemporaryDirectory() as temp:
            root, env = rollback.RollbackTests().setup(temp)
            env.pop("COMPOSE_FILE", None)
            with (root / ".env").open("a") as stream:
                stream.write("COMPOSE_FILE=compose.yaml:nested/deployment/compose.yaml\n")
            fake_docker = root / "bin" / "docker"
            fake_docker.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "args = sys.argv[1:]\n"
                "with open(os.environ['FAKE_LOG'], 'a') as log:\n"
                "    log.write(json.dumps([os.getcwd(), args]) + '\\n')\n"
                "assert 'COMPOSE_FILE' not in os.environ\n"
                "assert args[0] == 'compose' and 'config' in args\n"
                "sys.exit(4 if os.getcwd() == '/' else 0)\n"
            )
            fake_docker.chmod(0o755)
            run = subprocess.run(
                [str(root / "scripts/compose-update.sh"), "--confirm"],
                cwd=root, env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("preflight failed", run.stderr)
            self.assertIn("absolute paths", run.stderr)
            self.assertIn(str(root / ".env"), run.stderr)
            calls = [json.loads(line) for line in (root / "log").read_text().splitlines()]
            self.assertEqual([cwd for cwd, _ in calls], [str(root), "/"])
            for _, args in calls:
                self.assertEqual(args, ["compose", "--project-directory", str(root), "config", "--quiet"])

    def test_existing_core_for_checkout_blocks_wrong_selected_config(self):
        with tempfile.TemporaryDirectory() as temp:
            root, env = rollback.RollbackTests().setup(temp)
            (root / "deploy").mkdir()
            (root / "deploy/compose.minipc.yaml").touch()
            env.pop("COMPOSE_FILE", None)
            fake_docker = root / "bin" / "docker"
            fake_docker.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "assert 'COMPOSE_FILE' not in os.environ\n"
                "args = sys.argv[1:]\n"
                "with open(os.environ['FAKE_LOG'], 'a') as log:\n"
                "    log.write(json.dumps(args) + '\\n')\n"
                "if args[:1] == ['ps']:\n"
                "    print('other-core-container')\n"
                "elif args[:1] == ['compose'] and 'ps' in args:\n"
                "    pass\n"
                "elif args[:1] == ['compose'] and 'config' in args:\n"
                "    pass\n"
                "else:\n"
                "    sys.exit(3)\n"
            )
            fake_docker.chmod(0o755)
            run = subprocess.run(
                [str(root / "scripts/compose-update.sh"), "--confirm"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )

            self.assertNotEqual(run.returncode, 0)
            self.assertIn("COMPOSE_FILE", run.stderr)
            self.assertIn(str(root / ".env"), run.stderr)
            calls = [json.loads(line) for line in (root / "log").read_text().splitlines()]
            filters = next(call for call in calls if call[:1] == ["ps"])
            self.assertIn(f"label=com.docker.compose.project.working_dir={root}", filters)
            self.assertIn("label=com.docker.compose.service=mcp", filters)
            self.assertFalse(any("build" in call for call in calls))
            self.assertFalse(any("tag" in call for call in calls))
