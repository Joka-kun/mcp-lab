"""Compact resource controller for coordinator concurrency.

Reports the resources available to the workflow coordinator — CPU slots,
memory bytes and disk bytes — from primary sources only: this process's
cgroup limits resolved through /proc/self/cgroup minus current usage, one
unified CPU count (cgroup quota, cpuset and affinity), host available
memory and state-directory disk space, minus a documented headroom reserve
for MCP Lab itself and other host processes. Memory combines the cgroup
headroom with host availability as their minimum, so a container
coordinator is bounded by its own cgroup and never oversubscribes the host.

Every quantity may be ``None`` (unknown) or zero (exhausted); the two are
never conflated. The coordinator admits a run only when its memory budget
fits the available resources minus the reservations of running and starting
runs, so capacity grows and shrinks without restarting the coordinator and
consumption is counted exactly once. Unreadable sources degrade
conservatively to a single run at a time; known exhaustion admits zero.
"""
from __future__ import annotations

import math
import os
import shutil
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

# Per-run execution budget. These numbers are the single source for the
# Docker worker container flags and for capacity detection; changing one
# without the other is a bug.
RUN_MEMORY_BYTES = 512 * 1024 * 1024   # exact Docker hard memory limit
RUN_TMPFS_BYTES = 1024 * 1024 * 1024  # /tmp minimum; pages count against the worker's memory limit
RUN_CPUS = 1                           # docker run --cpus=1
RUN_PIDS_LIMIT = 64                    # docker run --pids-limit=64
# Checkout scratch, verification artifacts and the worker input staging on
# disk per run; generous, because disk is the least contended resource.
RUN_DISK_BYTES = 512 * 1024 * 1024

# Headroom kept for the MCP Lab coordinator itself (interpreter, SQLite,
# state) and host processes that are not workflow containers.
HOST_RESERVE_BYTES = 128 * 1024 * 1024

# cgroup v1 reports "no limit" as a huge page-aligned sentinel.
_V1_NO_LIMIT = 1 << 50


@dataclass(frozen=True, slots=True)
class ResourceReport:
    """Available resources for new runs; ``None`` means unknown, 0 exhausted."""

    cpu_slots: float | None
    memory_bytes: int | None
    disk_bytes: int | None


def cpu_budget(value: int | float) -> Fraction:
    """Budget finite CPU values by their canonical decimal, not binary ULPs."""
    return Fraction(str(value))


def cpu_budget_number(value: Fraction, *, round_up: bool) -> float:
    """Project exact broker accounting into the existing numeric health wire."""
    number = float(value)
    rendered = cpu_budget(number)
    # A reader budgets the shortest round-trippable decimal too. Do not
    # advertise more free CPU, or less reserved CPU, than was accounted for.
    if round_up and rendered < value:
        return math.nextafter(number, math.inf)
    if not round_up and rendered > value:
        return math.nextafter(number, -math.inf)
    return number


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def _group_paths() -> dict[str, str]:
    """This process's cgroup membership, resolved from /proc/self/cgroup.

    Keys: ``v2`` for the unified hierarchy and ``cpu``/``memory``/``cpuset``
    for the legacy controllers. An unreadable file yields no paths and the
    callers fall back to the cgroupfs root, which is correct inside a
    cgroup-namespaced container.
    """
    try:
        lines = Path("/proc/self/cgroup").read_text(encoding="ascii").splitlines()
    except (OSError, ValueError):
        return {}
    paths: dict[str, str] = {}
    for line in lines:
        fields = line.split(":", 2)
        if len(fields) != 3:
            continue
        identifiers, controllers, path = fields
        if identifiers == "0" and not controllers:
            paths.setdefault("v2", path)
            continue
        for controller in controllers.split(","):
            if controller in {"cpu", "memory", "cpuset"}:
                paths.setdefault(controller, path)
    return paths


def _cgroup_path(*parts: str) -> Path:
    """A cgroup file path with the process's group path folded in."""
    joined = "/".join(part.strip("/") for part in parts if part.strip("/"))
    return Path("/sys/fs/cgroup", joined) if joined else Path("/sys/fs/cgroup")


def _read_cpu_list(text: str | None) -> int | None:
    """Count the CPUs of a cpuset list such as ``0-3,8``; None when unknown."""
    if text is None:
        return None
    text = text.strip()
    if not text or text == "max":
        return None
    maximum = (1 << 32) - 1

    def index(value: str) -> int | None:
        if not value.isascii() or not value.isdecimal():
            return None
        # Avoid Python's large-integer conversion limit, including leading zeroes.
        digits = value.lstrip("0") or "0"
        if len(digits) > 10:
            return None
        number = int(digits)
        return number if number <= maximum else None

    total = 0
    last_end = -1
    for entry in text.split(","):
        low, separator, high = entry.partition("-")
        lo = index(low)
        hi = index(high) if separator else lo
        # Match the native parser: kernel ranges are sorted and disjoint.
        if lo is None or hi is None or lo <= last_end or hi < lo:
            return None
        total += hi - lo + 1
        if total > maximum:
            return None
        last_end = hi
    return total


def cpuset_count(group: dict[str, str] | None = None) -> int | None:
    """The CPU count pinned by the cpuset controller; None when unrestricted."""
    if group is None:
        group = _group_paths()
    if "v2" in group:
        candidates = [
            _cgroup_path(group["v2"], "cpuset.cpus.effective"),
            _cgroup_path(group["v2"], "cpuset.cpus"),
        ]
    else:
        candidates = [
            _cgroup_path("cpuset", group.get("cpuset", ""), "cpuset.effective_cpus"),
            _cgroup_path("cpuset", group.get("cpuset", ""), "cpuset.cpus"),
        ]
    for path in candidates:
        try:
            count = _read_cpu_list(path.read_text(encoding="ascii"))
        except (OSError, ValueError):
            continue
        if count is not None:
            return count
    return None


def _group_ancestors(group: str):
    """Yield visible cgroup ancestors, never crossing the mounted root."""
    if not group.startswith("/") or len(group.encode("utf-8")) > 4096:
        return
    relative = group.strip("/")
    parts = relative.split("/") if relative else []
    if len(parts) > 64 or any(
        not part or part in {".", ".."} or any(ord(char) < 32 or ord(char) == 127 for char in part)
        for part in parts
    ):
        return
    while parts:
        yield "/" + "/".join(parts)
        parts.pop()
    yield "/"


def cpu_quota_cpus(group: dict[str, str] | None = None) -> float | None:
    """Minimum known CPU quota across visible v2 and v1 ancestors."""
    if group is None:
        group = _group_paths()
    result = None
    for path in _group_ancestors(group.get("v2", "/")):
        try:
            fields = _cgroup_path(path, "cpu.max").read_text(encoding="ascii").split()
            if len(fields) == 2 and fields[0] != "max":
                quota, period = int(fields[0]), int(fields[1])
                if quota > 0 and period > 0:
                    count = quota / period
                    result = count if result is None else min(result, count)
        except (OSError, ValueError):
            pass
    for path in _group_ancestors(group.get("cpu", "/")):
        quota = _read_int(_cgroup_path("cpu", path, "cpu.cfs_quota_us"))
        period = _read_int(_cgroup_path("cpu", path, "cpu.cfs_period_us"))
        if quota is not None and quota > 0 and period is not None and period > 0:
            count = quota / period
            result = count if result is None else min(result, count)
    return result


def effective_cpu_count() -> int | None:
    """CPUs actually usable by this process: affinity, then core count."""
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = 0
    if affinity > 0:
        return affinity
    return os.cpu_count()


def memory_limit_bytes(group: dict[str, str] | None = None) -> int | None:
    """The effective cgroup memory limit of this process, or None if unlimited."""
    if group is None:
        group = _group_paths()
    limit = _read_int(_cgroup_path(group.get("v2", ""), "memory.max"))
    if limit is not None:
        return None if limit >= _V1_NO_LIMIT else limit
    limit = _read_int(
        _cgroup_path("memory", group.get("memory", ""), "memory.limit_in_bytes")
    )
    if limit is not None and limit < _V1_NO_LIMIT:
        return limit
    return None


def memory_current_bytes(group: dict[str, str] | None = None) -> int | None:
    """Current cgroup memory usage of this process's group, or None."""
    if group is None:
        group = _group_paths()
    current = _read_int(_cgroup_path(group.get("v2", ""), "memory.current"))
    if current is not None:
        return current
    return _read_int(
        _cgroup_path("memory", group.get("memory", ""), "memory.usage_in_bytes")
    )


def _host_memory_fields(*fields: str) -> dict[str, int | None]:
    """Read requested fields from one fresh kernel snapshot."""
    values: dict[str, int | None] = dict.fromkeys(fields)
    remaining = set(fields)
    try:
        lines = Path("/proc/meminfo").read_text(encoding="ascii").splitlines()
    except (OSError, ValueError):
        return values
    for line in lines:
        field, separator, value = line.partition(":")
        if separator and field in remaining:
            remaining.remove(field)
            try:
                values[field] = int(value.split()[0]) * 1024
            except (ValueError, IndexError):
                pass
            if not remaining:
                break
    return values


def _host_memory_field(field: str) -> int | None:
    return _host_memory_fields(field)[field]


def memory_available_bytes() -> int | None:
    """Host available memory from /proc/meminfo, or None when unreadable."""
    return _host_memory_field("MemAvailable")


def _memory_reserve(total: int) -> int:
    return max(HOST_RESERVE_BYTES, min(2 * 1024**3, total // 8))


def host_memory_headroom() -> int:
    """Conservative host memory envelope; leave room for unrelated services."""
    memory = _host_memory_fields("MemAvailable", "MemTotal")
    available = memory["MemAvailable"]
    if available is None:
        return 0
    total = memory["MemTotal"] or available
    return max(0, available - _memory_reserve(total))


def host_pid_budget() -> int:
    """Budget from the kernel task limit, current task count and memory headroom."""
    try:
        maximum = int(Path("/proc/sys/kernel/threads-max").read_text())
        used = int(Path("/proc/loadavg").read_text().split()[3].split("/")[1])
    except (OSError, ValueError, IndexError):
        return RUN_PIDS_LIMIT
    # Reserve half the free kernel tasks for the host, plus a memory-derived
    # envelope so small hosts do not advertise enormous thread budgets.
    total = _host_memory_field("MemTotal")
    memory_budget = RUN_MEMORY_BYTES if total is None else max(0, total - _memory_reserve(total))
    return max(0, min((maximum - used) // 2, memory_budget // (1024**2)))


def controller_fd_slots() -> int:
    """Conservative concurrency envelope for controller sockets, pipes and SQLite.

    Preserve the hard limit; on Linux a process may raise its own soft limit
    without privilege. Reserve descriptors for management and transient Git
    subprocesses. Unknown resource information degrades to a single slot.
    """
    import resource
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard != resource.RLIM_INFINITY and soft < hard:
            target = min(hard, max(soft, 128 + (host_pid_budget() // RUN_PIDS_LIMIT + 16) * 32))
            if target > soft:
                try:
                    resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
                    soft = target
                except (OSError, ValueError):
                    pass
        if soft == resource.RLIM_INFINITY:
            return max(1, host_pid_budget() // RUN_PIDS_LIMIT)
        return max(0, (soft - 128) // 32)
    except (OSError, ValueError):
        return 1


def _minimum_cpu_count(group: dict[str, str]) -> float | None:
    counts = [
        value for value in (cpu_quota_cpus(group), cpuset_count(group), effective_cpu_count())
        if value is not None
    ]
    return min(counts) if counts else None


def automatic_worker_budgets() -> tuple[float, int, int]:
    """Detect conservative deployment budgets from the local host."""
    group = _group_paths()
    count = _minimum_cpu_count(group)
    cpu = float(count) if count is not None else 1.0
    # Keep the host reserve when possible. A one-CPU job must fit where the
    # detected quota can supply one, but never round a fractional quota up.
    worker_cpu = min(cpu, max(float(RUN_CPUS), cpu * 0.75))
    total = _host_memory_field("MemTotal")
    memory = RUN_MEMORY_BYTES if total is None else max(0, total - _memory_reserve(total))
    return worker_cpu, memory, host_pid_budget()


def disk_free_bytes(path: Path) -> int | None:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def _cgroup_memory_headroom(group: dict[str, str]) -> int | None:
    """Minimum headroom across visible groups, including sibling pressure."""
    result = None
    for legacy, membership, prefix, limit_name, usage_name in (
        (False, "v2", (), "memory.max", "memory.current"),
        (True, "memory", ("memory",), "memory.limit_in_bytes", "memory.usage_in_bytes"),
    ):
        for path in _group_ancestors(group.get(membership, "/")):
            limit = _read_int(_cgroup_path(*prefix, path, limit_name))
            if limit is None or limit < 0 or (legacy and limit >= _V1_NO_LIMIT):
                continue
            usage = _read_int(_cgroup_path(*prefix, path, usage_name))
            headroom = limit - usage if usage is not None and usage >= 0 else 0
            result = headroom if result is None else min(result, headroom)
    return result


def report(state_dir: Path) -> ResourceReport:
    """Available resources for new runs, after the host headroom reserve."""
    # One effective CPU count: the minimum of the known cgroup quota,
    # cpuset and affinity constraints; all unknown degrades to None.
    group = _group_paths()
    count = _minimum_cpu_count(group)
    # Dispatch uses exact CPU budgets, including fractional worker profiles.
    # Round down only when calculating the number of standard-size workers.
    cpu_slots = count

    # Memory combines the cgroup headroom with Docker-host availability (the
    # minimum of the known values), so a container coordinator is bounded by
    # its own cgroup and never oversubscribes the host. The reserve is
    # subtracted exactly once and current usage is never re-subtracted from
    # what MemAvailable already nets out.
    headroom = _cgroup_memory_headroom(group)
    available = memory_available_bytes()
    if available is not None:
        headroom = available if headroom is None else min(headroom, available)
    memory_bytes = None if headroom is None else max(0, headroom - HOST_RESERVE_BYTES)

    free = disk_free_bytes(state_dir)
    disk_bytes = None if free is None else max(0, free - HOST_RESERVE_BYTES)

    return ResourceReport(cpu_slots=cpu_slots, memory_bytes=memory_bytes, disk_bytes=disk_bytes)


def budget_slots(resource_report: ResourceReport, memory_bytes: int) -> int:
    """How many runs of the given memory budget fit; zero when exhausted.

    An unknown source degrades conservatively to one run rather than
    guessing a large capacity; known exhaustion is never masked.
    """
    cpu = 1 if resource_report.cpu_slots is None else max(0, int(resource_report.cpu_slots // RUN_CPUS))
    memory = (
        1
        if resource_report.memory_bytes is None
        else max(0, resource_report.memory_bytes // max(1, memory_bytes))
    )
    disk = (
        1
        if resource_report.disk_bytes is None
        else max(0, resource_report.disk_bytes // RUN_DISK_BYTES)
    )
    return min(cpu, memory, disk)
