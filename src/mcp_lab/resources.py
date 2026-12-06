"""Compact resource controller for coordinator concurrency.

Derives how many workflow runs may execute concurrently from primary
resource sources — cgroup v2/v1 limits and current usage, host available
memory and state-directory disk space — divided by the fixed per-run
execution budget. Nothing is reserved between runs: capacity is re-read
whenever a coordinator slot is refilled, so scale-up and scale-down happen
without losing tasks. Unreadable sources degrade conservatively to one slot.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

# Per-run execution budget. These numbers are the single source for the
# Docker worker container flags and for capacity detection; changing one
# without the other is a bug.
RUN_MEMORY_BYTES = 512 * 1024 * 1024   # docker run --memory=512m
RUN_TMPFS_BYTES = 256 * 1024 * 1024    # tmpfs /tmp size=256m
RUN_CPUS = 1                           # docker run --cpus=1
RUN_PIDS_LIMIT = 64                    # docker run --pids-limit=64
# Checkout scratch, verification artifacts and the worker input staging on
# disk per run; generous, because disk is the least contended resource.
RUN_DISK_BYTES = 512 * 1024 * 1024

# A sanity bound against operator typos, not a parallelism policy: the
# effective concurrency is the smaller of the operator setting and the
# detected capacity (automatic mode) or the operator setting (explicit).
MAX_SLOTS = 256

# cgroup v1 reports "no limit" as a huge page-aligned sentinel.
_V1_NO_LIMIT = 1 << 50


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def cpu_quota_cpus() -> float | None:
    """CPU quota in whole CPUs from cgroup v2 or v1; None when unlimited."""
    try:
        fields = Path("/sys/fs/cgroup/cpu.max").read_text(encoding="ascii").split()
        if len(fields) == 2 and fields[0] != "max":
            quota, period = int(fields[0]), int(fields[1])
            if period > 0:
                return quota / period
    except (OSError, ValueError):
        pass
    quota = _read_int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"))
    period = _read_int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us"))
    if quota is not None and quota > 0 and period:
        return quota / period
    return None


def memory_limit_bytes() -> int | None:
    """The effective cgroup memory limit, or None when unlimited/unknown."""
    limit = _read_int(Path("/sys/fs/cgroup/memory.max"))
    if limit is not None:
        return None if limit >= _V1_NO_LIMIT else limit
    limit = _read_int(Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))
    if limit is not None and limit < _V1_NO_LIMIT:
        return limit
    return None


def memory_current_bytes() -> int | None:
    """Current cgroup memory usage, or None when unknown."""
    current = _read_int(Path("/sys/fs/cgroup/memory.current"))
    if current is not None:
        return current
    return _read_int(Path("/sys/fs/cgroup/memory/memory.usage_in_bytes"))


def memory_available_bytes() -> int | None:
    """Host available memory from /proc/meminfo, or None when unreadable."""
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def disk_free_bytes(path: Path) -> int | None:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def detected_capacity(state_dir: Path) -> int:
    """Concurrent runs the host can fit under the per-run budget, at least one."""
    quota = cpu_quota_cpus()
    cpu_slots = max(1, int((quota if quota is not None else float(os.cpu_count() or 1)) // RUN_CPUS))

    limit = memory_limit_bytes()
    if limit is not None:
        current = memory_current_bytes() or 0
        memory_budget = max(0, limit - current)
    else:
        available = memory_available_bytes()
        memory_budget = available if available is not None else 0
    if memory_budget <= 0:
        memory_slots = 1
    else:
        memory_slots = max(1, memory_budget // (RUN_MEMORY_BYTES + RUN_TMPFS_BYTES))

    free = disk_free_bytes(state_dir)
    disk_slots = 1 if free is None else max(1, int(free // RUN_DISK_BYTES))

    return max(1, min(cpu_slots, memory_slots, disk_slots, MAX_SLOTS))