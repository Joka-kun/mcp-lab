"""Differential Linux resource reads from the same existing scratch registry."""

import json
import os
import select
import shutil
import subprocess
import tempfile
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp_lab import resources
from mcp_lab.state import list_workspaces

from check import SNAPSHOT
from native_test_binary import native_test_binary


MIB = 1024**2
CG = "/sys/fs/cgroup"
TEST = "resource_report::matches_actual_resource_report"


def oracle_cases(registry):
    nested = "user.slice/user-123.slice/app.slice/worker.scope"
    cases = [
        {"name": "v2 parent-only CPU quota", "affinity": 8, "disk": 2 * 1024 * MIB,
         "online_count": None, "files": {
             "/proc/self/cgroup": "0::/tenant/job\n",
             f"{CG}/tenant/job/cpu.max": "max 100000",
             f"{CG}/tenant/cpu.max": "100000 100000",
             f"{CG}/cpu.max": "200000 100000",
         }},
        {"name": "v1 parent-only CPU quota", "affinity": 8, "disk": 2 * 1024 * MIB,
         "online_count": None, "files": {
             "/proc/self/cgroup": "3:cpu,cpuacct:/tenant/job\n",
             f"{CG}/cpu/tenant/job/cpu.cfs_quota_us": "-1",
             f"{CG}/cpu/tenant/cpu.cfs_quota_us": "50000",
             f"{CG}/cpu/tenant/cpu.cfs_period_us": "100000",
         }},
        {"name": "parent-only memory limit and sibling pressure", "affinity": 8, "disk": 2 * 1024 * MIB,
         "online_count": None, "files": {
             "/proc/self/cgroup": "0::/tenant/job\n",
             f"{CG}/tenant/job/memory.max": "max",
             f"{CG}/tenant/memory.max": str(1024 * MIB),
             f"{CG}/tenant/memory.current": str(900 * MIB),
             "/proc/meminfo": "MemAvailable: 8388608 kB\n",
         }},
        {"name": "v1 parent memory limit", "affinity": 8, "disk": 2 * 1024 * MIB,
         "online_count": None, "files": {
             "/proc/self/cgroup": "5:memory:/tenant/job\n",
             f"{CG}/memory/tenant/job/memory.limit_in_bytes": str(1 << 60),
             f"{CG}/memory/tenant/memory.limit_in_bytes": str(1024 * MIB),
             f"{CG}/memory/tenant/memory.usage_in_bytes": str(512 * MIB),
         }},
        {"name": "finite memory limit with unknown usage", "affinity": 8, "disk": 2 * 1024 * MIB,
         "online_count": None, "files": {
             "/proc/self/cgroup": "0::/tenant/job\n",
             f"{CG}/tenant/memory.max": str(1024 * MIB),
             "/proc/meminfo": "MemAvailable: 8388608 kB\n",
         }},
        {"name": "rootless nested v2", "affinity": 8, "disk": 2 * 1024 * MIB, "online_count": None,
         "files": {
             "/proc/self/cgroup": f"0::/{nested}\n",
             f"{CG}/{nested}/cpu.max": "150000 100000",
             f"{CG}/{nested}/cpuset.cpus.effective": "0-3,8",
             f"{CG}/{nested}/memory.max": str(1024 * MIB),
             f"{CG}/{nested}/memory.current": str(256 * MIB),
             "/proc/meminfo": "MemTotal: 1048576 kB\nMemAvailable: 921600 kB\n",
         }},
        {"name": "v1 nested and exhausted", "affinity": 12, "disk": 127 * MIB, "online_count": None,
         "files": {
             "/proc/self/cgroup": "3:cpu,cpuacct:/nested\n4:cpuset:/nested\n5:memory:/nested\n",
             f"{CG}/cpu/nested/cpu.cfs_quota_us": "50000",
             f"{CG}/cpu/nested/cpu.cfs_period_us": "100000",
             f"{CG}/cpuset/nested/cpuset.effective_cpus": "not-a-cpuset",
             f"{CG}/cpuset/nested/cpuset.cpus": "0,7-9",
             f"{CG}/memory/nested/memory.limit_in_bytes": str(512 * MIB),
             f"{CG}/memory/nested/memory.usage_in_bytes": str(600 * MIB),
             "/proc/meminfo": "MemAvailable: 9999999 kB\n",
         }},
        {"name": "hybrid quota fallback and unlimited memory", "affinity": 7, "disk": 128 * MIB,
         "online_count": None,
         "files": {
             "/proc/self/cgroup": "0::/tenant\n2:cpu:/legacy\n3:memory:/legacy\n",
             f"{CG}/tenant/cpu.max": "max 100000",
             f"{CG}/cpu/legacy/cpu.cfs_quota_us": "175000",
             f"{CG}/cpu/legacy/cpu.cfs_period_us": "100000",
             f"{CG}/tenant/cpuset.cpus.effective": "9-1",
             f"{CG}/tenant/cpuset.cpus": "0-7",
             f"{CG}/tenant/memory.max": "max",
             f"{CG}/memory/legacy/memory.limit_in_bytes": str(1 << 60),
             "/proc/meminfo": "MemAvailable: 262144 kB\n",
         }},
        {"name": "no controllers and online CPU fallback", "affinity": None, "disk": None, "online_count": 5,
         "files": {"/sys/devices/system/cpu/online": "0-3,8\n"}},
        {"name": "overlapping effective cpuset falls back", "affinity": 8, "disk": None,
         "online_count": None, "files": {
             "/proc/self/cgroup": "0::/tenant/job\n",
             f"{CG}/tenant/job/cpuset.cpus.effective": "0-3,2-5",
             f"{CG}/tenant/job/cpuset.cpus": "0-2",
         }},
        {"name": "invalid cpuset falls back to affinity", "affinity": 6, "disk": None,
         "online_count": None, "files": {
             "/proc/self/cgroup": "0::/tenant/job\n",
             f"{CG}/tenant/job/cpuset.cpus.effective": "0,0",
             f"{CG}/tenant/job/cpuset.cpus": "4294967296",
         }},
        {"name": "unknown sources", "affinity": None, "disk": None, "online_count": None, "files": {}},
        {"name": "cgroup root fallback and usage zero", "affinity": 5, "disk": 512 * MIB, "online_count": None,
         "files": {
             f"{CG}/cpu.max": "250000 100000",
             f"{CG}/memory.max": str(512 * MIB), f"{CG}/memory.current": "0",
             f"{CG}/memory/memory.usage_in_bytes": str(500 * MIB),
             "/proc/meminfo": "MemAvailable: invalid kB\nMemAvailable: 131072 kB\n",
         }},
        {"name": "only memory availability; v2 cpuset doesn't borrow v1", "affinity": 6, "disk": 1,
         "online_count": None,
         "files": {
             "/proc/self/cgroup": "0::/tenant\n1:cpuset:/legacy\n",
             f"{CG}/tenant/memory.max": str(1024 * MIB),
             f"{CG}/cpuset/legacy/cpuset.effective_cpus": "0",
             "/proc/meminfo": "MemAvailable: 65536 kB\n",
         }},
    ]

    for data in cases:
        def read_text(path, *_args, **_kwargs):
            if (value := data["files"].get(str(path))) is None:
                raise FileNotFoundError(path)
            return value

        def affinity(_):
            if data["affinity"] is None:
                raise OSError("fixture affinity unavailable")
            return set(range(data["affinity"]))

        def disk(path):
            if path != registry:
                raise AssertionError("resource report probed a path other than the fixture registry")
            if data["disk"] is None:
                raise OSError("fixture disk unavailable")
            return SimpleNamespace(free=data["disk"])

        # Exercise the actual Python parser and report arithmetic on the same
        # recorded inputs Rust receives. These mocks are not active for live reads.
        with (patch.object(Path, "read_text", new=read_text),
              patch.object(resources.os, "sched_getaffinity", side_effect=affinity),
              patch.object(resources.os, "cpu_count", return_value=data["online_count"]),
              patch.object(resources.shutil, "disk_usage", side_effect=disk)):
            data["expected"] = asdict(resources.report(registry))
    return cases


class BoundedLines:
    def __init__(self, process):
        self.fd = process.stdout.fileno()
        self.pending = b""

    def until(self, prefix, timeout=5.0):
        deadline = time.monotonic() + timeout
        notes = []
        while time.monotonic() < deadline:
            if b"\n" in self.pending:
                line, self.pending = self.pending.split(b"\n", 1)
                if line.startswith(prefix):
                    return line[len(prefix):]
                notes.append(line)
                if len(notes) > 100:
                    raise AssertionError("excess fixture process output")
                continue
            if not select.select([self.fd], [], [], max(0, deadline - time.monotonic()))[0]:
                break
            block = os.read(self.fd, 4096)
            if not block:
                break
            self.pending += block
            if len(self.pending) > 64 * 1024:
                raise AssertionError("excess fixture process frame")
        raise AssertionError((prefix, notes, self.pending))


class ResourceReportProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = native_test_binary()

    def test_native_and_python_sample_the_same_real_registry_and_kernel(self):
        with tempfile.TemporaryDirectory(prefix="core-spike-resource-", dir="/tmp") as tmp:
            root = Path(tmp)
            registry = root / "state"
            with patch.dict(os.environ, {"HOME": tmp, "MCP_LAB_STATE_DIR": str(registry)}, clear=True):
                self.assertEqual(list_workspaces(), [])
            database = registry / "state.sqlite3"
            snapshot = registry / SNAPSHOT
            shutil.copyfile(database, snapshot)
            snapshot.chmod(0o600)
            original = snapshot.read_bytes(), database.read_bytes()
            identity = registry.stat()
            cases = oracle_cases(registry)
            expected = {
                "v2 parent-only CPU quota": (1.0, None, 1920 * MIB),
                "v1 parent-only CPU quota": (0.5, None, 1920 * MIB),
                "parent-only memory limit and sibling pressure": (8, 0, 1920 * MIB),
                "v1 parent memory limit": (8, 384 * MIB, 1920 * MIB),
                "finite memory limit with unknown usage": (8, 0, 1920 * MIB),
                "rootless nested v2": (1.5, 640 * MIB, 1920 * MIB),
                "v1 nested and exhausted": (0.5, 0, 0),
                "hybrid quota fallback and unlimited memory": (1.75, 128 * MIB, 0),
                "no controllers and online CPU fallback": (5, None, None),
                "overlapping effective cpuset falls back": (3, None, None),
                "invalid cpuset falls back to affinity": (6, None, None),
                "unknown sources": (None, None, None),
                "cgroup root fallback and usage zero": (2.5, 384 * MIB, 384 * MIB),
                "only memory availability; v2 cpuset doesn't borrow v1": (6, 0, 0),
            }
            self.assertEqual(len(cases), len(expected))
            self.assertEqual(
                {case["name"]: tuple(case["expected"][key] for key in
                                    ("cpu_slots", "memory_bytes", "disk_bytes"))
                 for case in cases},
                expected,
            )
            (registry / "resource-oracles.json").write_text(json.dumps(cases))

            child = subprocess.Popen(
                [self.binary, "--ignored", "--exact", TEST, "--nocapture"],
                env={"HOME": tmp, "PATH": os.defpath, "MCP_LAB_RESOURCE_FIXTURE": str(registry),
                     "MCP_LAB_STATE_DIR": str(root / "must-not-open")},
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
            )
            try:
                lines = BoundedLines(child)
                lines.until(b"RESOURCE_READY")
                metrics = []
                for i in range(1, 6):
                    before = asdict(resources.report(registry))
                    gate_ns = time.monotonic_ns()
                    child.stdin.write(b"sample\n")
                    t0 = time.monotonic_ns()
                    middle = asdict(resources.report(registry))
                    t1 = time.monotonic_ns()
                    frame = json.loads(lines.until(b"RESOURCE_SAMPLE "))
                    after = asdict(resources.report(registry))
                    self.assertEqual((frame["device"], frame["inode"]), (identity.st_dev, identity.st_ino))
                    self.assertGreaterEqual(frame["start_ns"], gate_ns)
                    native_ns = frame["end_ns"] - frame["start_ns"]
                    self.assertGreater(native_ns, 0)
                    self.assertLess(native_ns, 500_000_000)
                    self.assertLess(t1 - t0, 500_000_000)
                    mutable = frame["report"]
                    self.assertTrue(all(entry["cpu_slots"] == mutable["cpu_slots"] for entry in (before, middle, after)))
                    overlaps = frame["start_ns"] < t1 and t0 < frame["end_ns"]
                    comparable = True
                    gaps = {}
                    for key, jitter in (("memory_bytes", 8 * MIB), ("disk_bytes", 4 * MIB)):
                        observed = [sample[key] for sample in (before, middle, after)]
                        native = mutable[key]
                        if native is None or any(value is None for value in observed):
                            self.assertTrue(native is None and all(value is None for value in observed), key)
                            gaps[key] = None
                            continue
                        low, high = min(observed), max(observed)
                        gap = max(low - native, native - high, 0)
                        gaps[key] = gap
                        if high - low > 32 * MIB or gap > jitter:
                            comparable = False
                    metrics.append((overlaps, comparable, native_ns, gaps))
                    if overlaps and comparable:
                        print("RESOURCE_PROOF", {"attempt": i, "kernel_samples_overlap": True,
                                                 "native_us": native_ns // 1000, "python_us": (t1 - t0) // 1000,
                                                 "gap_from_python_bracket_bytes": gaps}, flush=True)
                        break
                else:
                    self.fail(f"no stable overlapping probes on the same registry within five reads: {metrics}")
                child.stdin.close()
                self.assertEqual(child.wait(timeout=5), 0, lines.pending + child.stdout.read())
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
                child.stdin.close()
                child.stdout.close()
            self.assertEqual((snapshot.read_bytes(), database.read_bytes()), original)
            self.assertFalse((root / "must-not-open").exists())

    def test_native_refuses_a_private_directory_without_the_registry(self):
        with tempfile.TemporaryDirectory(prefix="core-spike-no-registry-", dir="/tmp") as tmp:
            result = subprocess.run(
                [self.binary, "--ignored", "--exact", TEST, "--nocapture"],
                env={"HOME": tmp, "PATH": os.defpath, "MCP_LAB_RESOURCE_FIXTURE": tmp,
                     "MCP_LAB_STATE_DIR": str(Path(tmp) / "must-not-open")},
                input="", text=True, capture_output=True, timeout=5,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("RESOURCE_READY", result.stdout)
            self.assertEqual(list(Path(tmp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
