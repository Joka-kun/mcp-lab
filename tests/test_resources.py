from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import resources
from mcp_lab.resources import (
    HOST_RESERVE_BYTES,
    RUN_DISK_BYTES,
    RUN_MEMORY_BYTES,
    ResourceReport,
    budget_slots,
    cpu_quota_cpus,
    effective_cpu_count,
    memory_limit_bytes,
    report,
)

GIB = 1024 ** 3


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

    def test_effective_cpu_count_prefers_affinity(self):
        with patch.object(resources.os, "sched_getaffinity", return_value={0, 1, 2, 3}):
            self.assertEqual(effective_cpu_count(), 4)

    def test_effective_cpu_count_falls_back_to_core_count(self):
        with (
            patch.object(resources.os, "sched_getaffinity", side_effect=OSError),
            patch.object(resources.os, "cpu_count", return_value=6),
        ):
            self.assertEqual(effective_cpu_count(), 6)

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


class ReportTests(unittest.TestCase):
    def _report(self, *, quota, cores, limit, current, available, free):
        with (
            patch.object(resources, "cpu_quota_cpus", return_value=quota),
            patch.object(resources, "effective_cpu_count", return_value=cores),
            patch.object(resources, "memory_limit_bytes", return_value=limit),
            patch.object(resources, "memory_current_bytes", return_value=current),
            patch.object(resources, "memory_available_bytes", return_value=available),
            patch.object(resources, "disk_free_bytes", return_value=free),
        ):
            return report(Path("/tmp/state"))

    def test_cgroup_limit_minus_current_minus_reserve(self):
        result = self._report(
            quota=None, cores=8, limit=4 * GIB, current=GIB, available=99 * GIB, free=99 * GIB,
        )
        # The cgroup limit path never re-subtracts what MemAvailable nets out.
        self.assertEqual(result.memory_bytes, 3 * GIB - HOST_RESERVE_BYTES)
        self.assertEqual(result.cpu_slots, 8)

    def test_host_memory_path_subtracts_only_the_reserve(self):
        result = self._report(
            quota=None, cores=8, limit=None, current=None, available=2 * GIB, free=99 * GIB,
        )
        self.assertEqual(result.memory_bytes, 2 * GIB - HOST_RESERVE_BYTES)

    def test_exhaustion_is_zero_not_unknown(self):
        exhausted = self._report(
            quota=None, cores=8, limit=2 * GIB, current=2 * GIB, available=None, free=0,
        )
        self.assertEqual(exhausted.memory_bytes, 0)
        self.assertEqual(exhausted.disk_bytes, 0)
        unknown = self._report(
            quota=None, cores=None, limit=None, current=None, available=None, free=None,
        )
        self.assertIsNone(unknown.memory_bytes)
        self.assertIsNone(unknown.cpu_slots)
        self.assertIsNone(unknown.disk_bytes)

    def test_fractional_cpu_quota_slots_floor(self):
        result = self._report(quota=2.5, cores=None, limit=None, current=None, available=8 * GIB, free=8 * GIB)
        self.assertEqual(result.cpu_slots, 2)

class BudgetSlotsTests(unittest.TestCase):
    def test_unknown_sources_admit_exactly_one_run(self):
        self.assertEqual(budget_slots(ResourceReport(None, None, None), RUN_MEMORY_BYTES), 1)
        self.assertEqual(budget_slots(ResourceReport(8, None, None), RUN_MEMORY_BYTES), 1)
        self.assertEqual(budget_slots(ResourceReport(None, 8 * GIB, None), RUN_MEMORY_BYTES), 1)

    def test_exhausted_sources_admit_zero(self):
        self.assertEqual(budget_slots(ResourceReport(8, 0, 8 * GIB), RUN_MEMORY_BYTES), 0)
        self.assertEqual(budget_slots(ResourceReport(0, 8 * GIB, 8 * GIB), RUN_MEMORY_BYTES), 0)
        self.assertEqual(budget_slots(ResourceReport(8, 8 * GIB, 0), RUN_MEMORY_BYTES), 0)

    def test_division_by_the_per_run_budget(self):
        self.assertEqual(
            budget_slots(ResourceReport(8, 4 * GIB, 8 * GIB), RUN_MEMORY_BYTES), 8,
        )
        # A larger declared budget admits fewer runs from the same memory.
        self.assertEqual(
            budget_slots(ResourceReport(8, 4 * GIB, 8 * GIB), 2 * GIB), 2,
        )

    def test_the_minimum_source_wins(self):
        self.assertEqual(
            budget_slots(ResourceReport(2, 8 * GIB, 2 * RUN_DISK_BYTES), RUN_MEMORY_BYTES), 2,
        )
        # A disk that barely fits one run's budget caps the whole report.
        self.assertEqual(
            budget_slots(ResourceReport(8, 8 * GIB, RUN_DISK_BYTES + 1), RUN_MEMORY_BYTES), 1,
        )


if __name__ == "__main__":
    unittest.main()