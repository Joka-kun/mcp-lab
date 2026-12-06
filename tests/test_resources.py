from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import resources
from mcp_lab.resources import (
    MAX_SLOTS,
    RUN_MEMORY_BYTES,
    RUN_TMPFS_BYTES,
    cpu_quota_cpus,
    detected_capacity,
    memory_limit_bytes,
)


def _fake_path(files: dict[str, str]):
    class FakePath:
        def __init__(self, raw):
            self._raw = str(raw)

        def read_text(self, encoding="ascii"):
            if self._raw in files:
                return files[self._raw]
            raise OSError("missing")

        def __str__(self):
            return self._raw

    return patch("mcp_lab.resources.Path", FakePath)


class CgroupParsingTests(unittest.TestCase):
    def test_cpu_quota_reads_cgroup_v2(self):
        with _fake_path({"/sys/fs/cgroup/cpu.max": "200000 100000\n"}):
            self.assertEqual(cpu_quota_cpus(), 2.0)

    def test_cpu_quota_unlimited_v2_falls_through_to_v1(self):
        with _fake_path({"/sys/fs/cgroup/cpu.max": "max 100000\n"}):
            self.assertIsNone(cpu_quota_cpus())

    def test_cpu_quota_reads_cgroup_v1(self):
        with _fake_path({
            "/sys/fs/cgroup/cpu/cpu.cfs_quota_us": "150000\n",
            "/sys/fs/cgroup/cpu/cpu.cfs_period_us": "100000\n",
        }):
            self.assertEqual(cpu_quota_cpus(), 1.5)

    def test_cpu_quota_missing_sources_are_none(self):
        with _fake_path({}):
            self.assertIsNone(cpu_quota_cpus())

    def test_memory_limit_reads_v2_and_ignores_the_v1_sentinel(self):
        with _fake_path({"/sys/fs/cgroup/memory.max": "2147483648\n"}):
            self.assertEqual(memory_limit_bytes(), 2147483648)
        with _fake_path({"/sys/fs/cgroup/memory.max": "max\n"}):
            self.assertIsNone(memory_limit_bytes())
        with _fake_path({"/sys/fs/cgroup/memory/memory.limit_in_bytes": str(1 << 63)}):
            self.assertIsNone(memory_limit_bytes())

    def test_memory_available_parses_meminfo(self):
        with _fake_path({"/proc/meminfo": "MemTotal:  16384 kB\nMemAvailable: 1048576 kB\n"}):
            self.assertEqual(resources.memory_available_bytes(), 1048576 * 1024)

    def test_memory_available_unreadable_is_none(self):
        with _fake_path({}):
            self.assertIsNone(resources.memory_available_bytes())


class CapacityTests(unittest.TestCase):
    def _capacity(self, *, cpu, limit, current, available, free):
        with (
            patch.object(resources, "cpu_quota_cpus", return_value=cpu),
            patch.object(resources, "memory_limit_bytes", return_value=limit),
            patch.object(resources, "memory_current_bytes", return_value=current),
            patch.object(resources, "memory_available_bytes", return_value=available),
            patch.object(resources, "disk_free_bytes", return_value=free),
        ):
            return detected_capacity(Path("/tmp/state"))

    def test_capacity_divides_the_per_run_budget(self):
        # 4 CPUs, 8 GiB of memory, 4 GiB of disk -> 4 runs (memory allows 10).
        self.assertEqual(
            self._capacity(cpu=4.0, limit=8 * 1024**3, current=0, available=None, free=4 * 1024**3),
            4,
        )
        # A half-CPU quota still admits exactly one run.
        self.assertEqual(
            self._capacity(cpu=0.5, limit=None, available=8 * 1024**3, current=None, free=None),
            1,
        )

    def test_capacity_uses_host_memory_when_no_cgroup_limit_exists(self):
        # No cgroup limit: MemAvailable of one budget fits one run, two fit two.
        self.assertEqual(
            self._capacity(cpu=8.0, limit=None, available=RUN_MEMORY_BYTES + RUN_TMPFS_BYTES,
                           current=None, free=100 * 1024**3),
            1,
        )
        self.assertEqual(
            self._capacity(cpu=8.0, limit=None, available=2 * (RUN_MEMORY_BYTES + RUN_TMPFS_BYTES),
                           current=None, free=100 * 1024**3),
            2,
        )

    def test_subtracted_cgroup_usage_shrinks_capacity(self):
        limit = 2 * (RUN_MEMORY_BYTES + RUN_TMPFS_BYTES)
        self.assertEqual(
            self._capacity(cpu=8.0, limit=limit, current=limit - RUN_MEMORY_BYTES,
                           available=None, free=None),
            1,
        )

    def test_exhausted_resources_degrade_to_one_slot(self):
        # Zero free memory and an unreadable disk still admit one run.
        self.assertEqual(
            self._capacity(cpu=16.0, limit=None, available=0, current=None, free=None),
            1,
        )
        self.assertEqual(
            self._capacity(cpu=16.0, limit=RUN_MEMORY_BYTES, current=RUN_MEMORY_BYTES,
                           available=None, free=None),
            1,
        )

    def test_capacity_is_clamped_to_the_sanity_bound(self):
        with (
            patch.object(resources, "cpu_quota_cpus", return_value=10_000.0),
            patch.object(resources, "memory_limit_bytes", return_value=None),
            patch.object(resources, "memory_current_bytes", return_value=None),
            patch.object(resources, "memory_available_bytes", return_value=10_000 * 1024**3),
            patch.object(resources, "disk_free_bytes", return_value=10_000 * 1024**3),
        ):
            self.assertEqual(detected_capacity(Path("/tmp/state")), MAX_SLOTS)


if __name__ == "__main__":
    unittest.main()