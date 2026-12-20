"""Validate the rendered worker configuration without starting containers."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class WorkflowWorkerComposeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("docker"):
            raise unittest.SkipTest("Docker Compose CLI is unavailable")
        result = subprocess.run(
            ["docker", "compose", "version"], capture_output=True, check=False
        )
        if result.returncode:
            raise unittest.SkipTest("Docker Compose CLI is unavailable")

    def render(self, minipc, native=False):
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", "/tmp"),
            "MCP_LAB_IMAGE": "mcp-lab:qualification",
            "MCP_LAB_STATE_ROOT": "/var/lib/mcp-lab/.state",
            "MCP_LAB_PROJECTS_ROOT": "/srv/mcp-projects",
            "MCP_LAB_PROJECTS_UID": "1000",
            "MCP_LAB_STATE_GID": "1000",
            "MCP_LAB_BROKER_DOCKER_GID": "1000",
            "MCP_LAB_ROOTLESS_WORKER_GID": "1000",
            "MCP_LAB_DOCKER_SOCKET_DIR": "/run/user/1000/docker",
        }
        argv = ["docker", "compose", "--env-file", "/dev/null", "-f", "compose.yaml"]
        if minipc:
            argv += ["-f", "deploy/compose.minipc.yaml"]
        if native:
            argv += ["-f", "deploy/compose.native-isolation.yaml"]
        argv += ["config", "--format", "json"]
        result = subprocess.run(
            argv, cwd=ROOT, env=env, capture_output=True, text=True, check=True
        )
        return json.loads(result.stdout)["services"]

    def test_worker_matches_broker_and_core(self):
        for minipc in (False, True):
            with self.subTest(minipc=minipc):
                services = self.render(minipc)
                worker, core, broker = (
                    services["workflow-worker"], services["mcp"], services["broker"]
                )
                env = worker["environment"]
                self.assertEqual(worker["image"], core["image"])
                self.assertEqual(worker["command"][-1], broker["command"][
                    broker["command"].index("--image") + 1
                ])
                self.assertEqual(worker["network_mode"], "none")
                self.assertTrue(worker["read_only"])
                self.assertIn("ALL", worker["cap_drop"])
                self.assertEqual(worker["user"], "65532:65532")
                self.assertEqual(
                    env["MCP_LAB_STATE_DIR"], core["environment"]["MCP_LAB_STATE_DIR"]
                )
                self.assertEqual(
                    env["MCP_LAB_EXECUTION_ROOT"],
                    broker["command"][broker["command"].index("--execution-root") + 1],
                )
                self.assertEqual(
                    env["MCP_LAB_BROKER_SOCKET"],
                    broker["command"][broker["command"].index("--socket") + 1],
                )
                self.assertEqual(
                    env["MCP_LAB_TEST_PROFILES_JSON"],
                    core["environment"]["MCP_LAB_TEST_PROFILES_JSON"],
                )
                self.assertEqual(
                    env["MCP_LAB_DEFAULT_TEST_PROFILE"],
                    core["environment"]["MCP_LAB_DEFAULT_TEST_PROFILE"],
                )
                mounts = {v["target"]: v for v in worker["volumes"]}
                state = env["MCP_LAB_EXECUTION_ROOT"]
                projects = env["MCP_LAB_PROJECTS_ROOT"]
                self.assertFalse(mounts[state].get("read_only", False))
                self.assertTrue(mounts[projects]["read_only"])
                self.assertEqual(set(mounts), {state, projects})

    def test_native_profile_is_shared_with_worker(self):
        for minipc in (False, True):
            with self.subTest(minipc=minipc):
                services = self.render(minipc, native=True)
                core = set(services["mcp"]["security_opt"])
                worker = set(services["workflow-worker"]["security_opt"])
                self.assertEqual(worker, core)
                self.assertIn("systempaths=unconfined", worker)
                self.assertIn("apparmor=mcp-lab-native-v1", worker)
                self.assertTrue(any(opt.startswith("seccomp=") for opt in worker))
                self.assertEqual(services["workflow-worker"]["network_mode"], "none")


if __name__ == "__main__":
    unittest.main()
