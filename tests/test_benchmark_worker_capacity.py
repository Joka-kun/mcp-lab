"""Regression for the actual Python source sent to disposable containers."""
import os
import unittest
from unittest.mock import patch, Mock
from scripts.benchmarks.benchmark_worker_capacity import (
    WORKER_CODE, docker, local_docker_endpoint,
)

class WorkerCapacityBenchmarkTests(unittest.TestCase):
    def test_worker_command_is_executable_python(self):
        compile(WORKER_CODE, "<worker command>", "exec")
        self.assertIn("\nwhile ", WORKER_CODE)


    @patch.dict(os.environ, {"DOCKER_HOST": "unix:///tmp/fixture.sock"}, clear=True)
    @patch("scripts.benchmarks.benchmark_worker_capacity.docker")
    def test_explicit_host_does_not_inspect_default_context(self, cli):
        self.assertEqual(local_docker_endpoint(), "unix:///tmp/fixture.sock")
        cli.assert_not_called()

    @patch.dict(os.environ, {"DOCKER_CONTEXT": "fixture", "DOCKER_HOST": "tcp://remote:2375"}, clear=True)
    @patch("scripts.benchmarks.benchmark_worker_capacity.docker", return_value="unix:///tmp/fixture.sock")
    def test_context_precedes_host(self, cli):
        self.assertEqual(local_docker_endpoint(), "unix:///tmp/fixture.sock")
        cli.assert_called_once_with("context", "inspect", "--format", "{{.Endpoints.docker.Host}}", "fixture")

    @patch.dict(os.environ, {"DOCKER_HOST": "ssh://remote"}, clear=True)
    def test_nonlocal_endpoint_refused(self):
        with self.assertRaisesRegex(RuntimeError, "local Docker"):
            local_docker_endpoint()

    @patch.dict(os.environ, {}, clear=True)
    @patch("scripts.benchmarks.benchmark_worker_capacity.docker", return_value="unix:///var/run/docker.sock")
    def test_default_context(self, cli):
        self.assertEqual(local_docker_endpoint(), "unix:///var/run/docker.sock")
        cli.assert_called_once_with("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")

    @patch.dict(os.environ, {"DOCKER_CONTEXT": "other", "DOCKER_HOST": "ssh://remote"}, clear=True)
    @patch("scripts.benchmarks.benchmark_worker_capacity.subprocess.run")
    def test_all_operations_pin_resolved_endpoint(self, run):
        run.return_value = Mock(returncode=0, stdout="ok", stderr="")
        self.assertEqual(docker("ps", endpoint="unix:///tmp/fixture.sock"), "ok")
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["docker", "--host", "unix:///tmp/fixture.sock", "ps"])
        self.assertNotIn("DOCKER_CONTEXT", kwargs["env"])
        self.assertNotIn("DOCKER_HOST", kwargs["env"])
