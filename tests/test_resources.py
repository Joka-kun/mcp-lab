from __future__ import annotations

import tempfile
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
        def __init__(self, *parts):
            self._raw = "/".join(str(part) for part in parts) if len(parts) > 1 else str(parts[0])

        def read_text(self, encoding="ascii"):
            if self._raw in files:
                return files[self._raw]
            raise OSError("missing")

        def __str__(self):
            return self._raw

    return patch("mcp_lab.resources.Path", FakePath)


class CgroupParsingTests(unittest.TestCase):
    def test_cpu_list_rejects_overlap_and_matches_native_bounds(self):
        for text, expected in (
            ("0-3,8\n", 5), ("0,1-3,7", 5), ("4294967295", 1),
            ("0,0", None), ("0-3,2-5", None), ("0-3,3", None),
            ("8,0-3", None), ("9-1", None), ("0-4294967295", None),
            ("0,", None), ("+1", None), ("1-+2", None),
            ("4294967296", None), ("0" * 5000 + "1", 1),
            ("０", None), ("²", None), ("", None), ("max", None),
        ):
            with self.subTest(text=text[:80]):
                self.assertEqual(resources._read_cpu_list(text), expected)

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
        for invalid in ("0 100000", "-1 100000", "100000 0"):
            with self.subTest(invalid=invalid), _fake_path({"/sys/fs/cgroup/cpu.max": invalid}):
                self.assertIsNone(cpu_quota_cpus())
        with _fake_path({"/sys/fs/cgroup/cpu/cpu.cfs_quota_us": "50000",
                         "/sys/fs/cgroup/cpu/cpu.cfs_period_us": "-100000"}):
            self.assertIsNone(cpu_quota_cpus())

    def test_cpu_quota_observes_visible_ancestors(self):
        files = {
            "/sys/fs/cgroup/tenant/job/cpu.max": "max 100000",
            "/sys/fs/cgroup/tenant/cpu.max": "100000 100000",
            "/sys/fs/cgroup/cpu.max": "200000 100000",
        }
        with _fake_path(files):
            self.assertEqual(cpu_quota_cpus({"v2": "/tenant/job"}), 1.0)
            files["/sys/fs/cgroup/tenant/job/cpu.max"] = "25000 100000"
            self.assertEqual(cpu_quota_cpus({"v2": "/tenant/job"}), 0.25)
        with _fake_path({
            "/sys/fs/cgroup/cpu/tenant/job/cpu.cfs_quota_us": "-1",
            "/sys/fs/cgroup/cpu/tenant/cpu.cfs_quota_us": "50000",
            "/sys/fs/cgroup/cpu/tenant/cpu.cfs_period_us": "100000",
        }):
            self.assertEqual(cpu_quota_cpus({"cpu": "/tenant/job"}), 0.5)
        self.assertEqual(list(resources._group_ancestors("/a/b")), ["/a/b", "/a", "/"])
        self.assertEqual(list(resources._group_ancestors("/")), ["/"])
        self.assertEqual(list(resources._group_ancestors("/a/../b")), [])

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

    def test_host_pressure_is_not_a_permanent_resource_ceiling(self):
        with (
            _fake_path({"/proc/meminfo": "MemTotal: 33554432 kB\nMemAvailable: 524288 kB\n"}),
            patch.object(resources, "cpu_quota_cpus", return_value=None),
            patch.object(resources, "cpuset_count", return_value=None),
            patch.object(resources, "effective_cpu_count", return_value=24),
            patch.object(resources, "host_pid_budget", return_value=8192),
        ):
            self.assertEqual(resources.host_memory_headroom(), 0)
            self.assertEqual(resources.automatic_worker_budgets(), (18.0, 30 * GIB, 8192))

    def test_auto_cpu_preserves_fractional_quotas_and_accepts_one_standard_worker(self):
        for detected, expected in ((None, 1.0), (0.10, 0.10), (0.50, 0.50),
                                   (1.0, 1.0), (1.25, 1.0), (2.0, 1.5), (24.0, 18.0)):
            with (
                self.subTest(detected=detected),
                patch.object(resources, "_minimum_cpu_count", return_value=detected),
                patch.object(resources, "_host_memory_field", return_value=8 * GIB),
                patch.object(resources, "host_pid_budget", return_value=4096),
            ):
                self.assertEqual(resources.automatic_worker_budgets(), (expected, 7 * GIB, 4096))

    def test_host_memory_headroom_reads_one_fresh_snapshot(self):
        with patch.object(resources, "Path") as path:
            read = path.return_value.read_text
            read.side_effect = [
                "MemTotal: 8388608 kB\nMemAvailable: 4194304 kB\n",
                "MemTotal: 8388608 kB\nMemAvailable: 2097152 kB\n",
            ]
            self.assertEqual(resources.host_memory_headroom(), 3 * GIB)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(resources.host_memory_headroom(), GIB)
            self.assertEqual(read.call_count, 2)

    def test_host_memory_headroom_missing_or_malformed_fields(self):
        for meminfo, expected in (
            ("MemTotal: 8388608 kB\n", 0),
            ("MemAvailable: unknown\nMemTotal: 8388608 kB\n", 0),
            ("MemTotal: invalid\nMemAvailable: 4194304 kB\n", 7 * GIB // 2),
            ("MemAvailable: 4194304 kB\n", 7 * GIB // 2),
        ):
            with self.subTest(meminfo=meminfo), _fake_path({"/proc/meminfo": meminfo}):
                self.assertEqual(resources.host_memory_headroom(), expected)

    def test_controller_fd_budget_respects_hard_limit(self):
        import resource
        with (
            patch("resource.getrlimit", return_value=(1024, 4096)),
            patch("resource.setrlimit") as setrlimit,
            patch.object(resources, "host_pid_budget", return_value=8192),
        ):
            self.assertEqual(resources.controller_fd_slots(), (4096 - 128) // 32)
            setrlimit.assert_called_once_with(resource.RLIMIT_NOFILE, (4096, 4096))

    def test_memory_available_unreadable_is_none(self):
        with _fake_path({}):
            self.assertIsNone(resources.memory_available_bytes())


class ReportTests(unittest.TestCase):
    def _report(self, *, quota, cores, cpuset=None, limit, current, available, free):
        files = {
            path: str(value) for path, value in (
                ("/sys/fs/cgroup/memory.max", limit),
                ("/sys/fs/cgroup/memory.current", current),
            ) if value is not None
        }
        with (
            _fake_path(files),
            patch.object(resources, "cpu_quota_cpus", return_value=quota),
            patch.object(resources, "cpuset_count", return_value=cpuset),
            patch.object(resources, "effective_cpu_count", return_value=cores),
            patch.object(resources, "memory_available_bytes", return_value=available),
            patch.object(resources, "disk_free_bytes", return_value=free),
        ):
            return report(Path("/tmp/state"))
    def test_memory_headroom_uses_each_ancestor_and_sibling_usage(self):
        files = {
            "/proc/self/cgroup": "0::/tenant/job\n",
            "/sys/fs/cgroup/tenant/job/memory.max": "max",
            "/sys/fs/cgroup/tenant/memory.max": str(GIB),
            "/sys/fs/cgroup/tenant/memory.current": str(900 * 1024**2),
            "/proc/meminfo": "MemAvailable: 8388608 kB\n",
        }
        with _fake_path(files), patch.object(resources, "disk_free_bytes", return_value=8 * GIB):
            self.assertEqual(report(Path("/tmp/state")).memory_bytes, 0)
            files["/sys/fs/cgroup/tenant/memory.current"] = str(GIB // 2)
            self.assertEqual(report(Path("/tmp/state")).memory_bytes, 384 * 1024**2)
            files["/sys/fs/cgroup/tenant/job/memory.max"] = str(GIB // 4)
            files["/sys/fs/cgroup/tenant/job/memory.current"] = str(GIB // 16)
            self.assertEqual(report(Path("/tmp/state")).memory_bytes, 64 * 1024**2)
            del files["/sys/fs/cgroup/tenant/memory.current"]
            self.assertEqual(report(Path("/tmp/state")).memory_bytes, 0)
        with _fake_path({
            "/proc/self/cgroup": "5:memory:/tenant/job\n",
            "/sys/fs/cgroup/memory/tenant/job/memory.limit_in_bytes": str(1 << 60),
            "/sys/fs/cgroup/memory/tenant/memory.limit_in_bytes": str(GIB),
            "/sys/fs/cgroup/memory/tenant/memory.usage_in_bytes": str(GIB // 2),
        }):
            self.assertEqual(report(Path("/tmp/state")).memory_bytes, 384 * 1024**2)

    def test_memory_headroom_respects_root_and_never_pairs_across_controllers(self):
        for membership, base, limit, usage, unlimited in (
            ("0::/tenant/job", "/sys/fs/cgroup", "memory.max", "memory.current", "max"),
            ("5:memory:/tenant/job", "/sys/fs/cgroup/memory", "memory.limit_in_bytes",
             "memory.usage_in_bytes", str(1 << 60)),
        ):
            files = {
                "/proc/self/cgroup": membership,
                f"{base}/tenant/job/{limit}": unlimited,
                f"{base}/tenant/job/{usage}": str(GIB),
                f"{base}/tenant/{limit}": str(8 * GIB),
                f"{base}/tenant/{usage}": str(2 * GIB),
                f"{base}/{limit}": str(4 * GIB),
                f"{base}/{usage}": str(3 * GIB),
                "/proc/meminfo": "MemAvailable: 16777216 kB",
            }
            with self.subTest(membership=membership), _fake_path(files):
                self.assertEqual(report(Path("/tmp/state")).memory_bytes, GIB - HOST_RESERVE_BYTES)
                files[f"{base}/{usage}"] = str(4 * GIB)
                self.assertEqual(report(Path("/tmp/state")).memory_bytes, 0)
                del files[f"{base}/{usage}"]
                # A finite limit without its own usage does not establish capacity.
                other_base, other_usage = (
                    ("/sys/fs/cgroup/memory", "memory.usage_in_bytes")
                    if base == "/sys/fs/cgroup" else ("/sys/fs/cgroup", "memory.current")
                )
                files[f"{other_base}/{other_usage}"] = "0"
                self.assertEqual(report(Path("/tmp/state")).memory_bytes, 0)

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

    def test_memory_takes_the_minimum_of_cgroup_headroom_and_host(self):
        result = self._report(
            quota=None, cores=8, limit=8 * GIB, current=GIB, available=3 * GIB, free=99 * GIB,
        )
        # min(8-1, 3) GiB = 3 GiB, and the reserve is subtracted exactly once.
        self.assertEqual(result.memory_bytes, 3 * GIB - HOST_RESERVE_BYTES)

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

    def test_fractional_cpu_quota_preserved_for_dispatch(self):
        for quota, standard_slots in ((0.5, 0), (2.5, 2)):
            with self.subTest(quota=quota):
                result = self._report(quota=quota, cores=None, limit=None, current=None, available=8 * GIB, free=8 * GIB)
                self.assertEqual(result.cpu_slots, quota)
                self.assertGreaterEqual(result.cpu_slots, 0.25)
                slots = budget_slots(result, RUN_MEMORY_BYTES)
                self.assertEqual(slots, standard_slots)
                self.assertIs(type(slots), int)

    def test_each_report_resolves_v2_group_paths_once_without_stale_cache(self):
        files = {
            "/proc/self/cgroup": "0::/tenant/job\n",
            "/sys/fs/cgroup/tenant/job/cpu.max": "200000 100000\n",
            "/sys/fs/cgroup/tenant/job/cpuset.cpus.effective": "0-3\n",
            "/sys/fs/cgroup/tenant/job/memory.max": str(4 * GIB),
            "/sys/fs/cgroup/tenant/job/memory.current": str(GIB),
        }
        with (
            _fake_path(files),
            patch.object(resources, "effective_cpu_count", return_value=8),
            patch.object(resources, "memory_available_bytes", return_value=8 * GIB),
            patch.object(resources, "disk_free_bytes", return_value=8 * GIB),
            patch.object(resources, "_group_paths", wraps=resources._group_paths) as group_paths,
        ):
            first = report(Path("/tmp/state"))
            self.assertEqual(group_paths.call_count, 1)
            files["/proc/self/cgroup"] = "0::/other/job\n"
            files["/sys/fs/cgroup/other/job/cpu.max"] = "100000 100000\n"
            files["/sys/fs/cgroup/other/job/cpuset.cpus.effective"] = "0-1\n"
            files["/sys/fs/cgroup/other/job/memory.max"] = str(2 * GIB)
            files["/sys/fs/cgroup/other/job/memory.current"] = str(GIB)
            second = report(Path("/tmp/state"))
            self.assertEqual(group_paths.call_count, 2)
        self.assertEqual((first.cpu_slots, second.cpu_slots), (2, 1))
        self.assertEqual((first.memory_bytes, second.memory_bytes), (3 * GIB - HOST_RESERVE_BYTES, GIB - HOST_RESERVE_BYTES))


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


class RealCgroupTests(unittest.TestCase):
    """The controller must agree with the real cgroup sources of its host."""

    @unittest.skipUnless(Path("/sys/fs/cgroup").is_dir(), "no cgroup hierarchy")
    def test_real_sources_produce_a_coherent_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = report(Path(temporary))
        for value in (result.cpu_slots, result.memory_bytes, result.disk_bytes):
            self.assertTrue(value is None or value >= 0)
        # Affinity is readable on every Linux host, so slots are always known.
        self.assertIsNotNone(result.cpu_slots)
        counts = [
            value
            for value in (cpu_quota_cpus(), resources.cpuset_count(), effective_cpu_count())
            if value is not None
        ]
        self.assertEqual(result.cpu_slots, min(counts))



class CgroupGroupPathTests(unittest.TestCase):
    def test_nested_v2_group_paths_are_resolved(self):
        with _fake_path({
            "/proc/self/cgroup": "0::/kubepods/besteffort/pod-abc\n",
            "/sys/fs/cgroup/kubepods/besteffort/pod-abc/cpu.max": "400000 100000\n",
            "/sys/fs/cgroup/kubepods/besteffort/pod-abc/memory.max": "2147483648\n",
        }):
            self.assertEqual(cpu_quota_cpus(), 4.0)
            self.assertEqual(memory_limit_bytes(), 2147483648)

    def test_v1_controller_paths_are_resolved(self):
        with _fake_path({
            "/proc/self/cgroup": "11:memory:/docker/abc\n3:cpu,cpuacct:/docker/abc\n",
            "/sys/fs/cgroup/cpu/docker/abc/cpu.cfs_quota_us": "300000\n",
            "/sys/fs/cgroup/cpu/docker/abc/cpu.cfs_period_us": "100000\n",
            "/sys/fs/cgroup/memory/docker/abc/memory.limit_in_bytes": "1073741824\n",
        }):
            self.assertEqual(cpu_quota_cpus(), 3.0)
            self.assertEqual(memory_limit_bytes(), 1073741824)

    def test_cpuset_lists_are_counted(self):
        with _fake_path({
            "/proc/self/cgroup": "0::/\n",
            "/sys/fs/cgroup/cpuset.cpus.effective": "0-3,8\n",
        }):
            self.assertEqual(resources.cpuset_count(), 5)
        with _fake_path({
            "/proc/self/cgroup": "0::/\n",
            "/sys/fs/cgroup/cpuset.cpus.effective": "max\n",
        }):
            self.assertIsNone(resources.cpuset_count())
        with _fake_path({
            "/proc/self/cgroup": "0::/\n",
            "/sys/fs/cgroup/cpuset.cpus.effective": "3-6\n",
        }):
            self.assertEqual(resources.cpuset_count(), 4)

    def test_cpu_slots_unify_quota_cpuset_and_affinity(self):
        with _fake_path({
            "/proc/self/cgroup": "0::/\n",
            "/sys/fs/cgroup/cpu.max": "800000 100000\n",
            "/sys/fs/cgroup/cpuset.cpus.effective": "0-5\n",
        }):
            with patch.object(resources.os, "sched_getaffinity", return_value=set(range(16))):
                result = report(Path("/tmp/state"))
        # min(quota 8, cpuset 6, affinity 16) = 6 slots.
        self.assertEqual(result.cpu_slots, 6)


if __name__ == "__main__":
    unittest.main()
