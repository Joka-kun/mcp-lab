"""Regression for the actual Python source sent to disposable containers."""
import unittest
from scripts.benchmarks.benchmark_worker_capacity import WORKER_CODE

class WorkerCapacityBenchmarkTests(unittest.TestCase):
    def test_worker_command_is_executable_python(self):
        compile(WORKER_CODE, "<worker command>", "exec")
        self.assertIn("\nwhile ", WORKER_CODE)
