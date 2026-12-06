# Design: Dynamic resource admission without fixed ceilings

## Context

`work_queue` is the single coordinator: one process per state directory
guarded by `worker.lock`, draining `run_store.recoverable_ids()` into a
`ThreadPoolExecutor` sized once at startup. The previous correction removed
the two-slot constant but introduced `MAX_SLOTS = 256`, a fixed pool, a
one-slot clamp that hides true exhaustion, and an explicit-mode bypass of
admission control. Each started run executes one Docker worker container
(1 CPU, 512 MiB, 256 MiB tmpfs, no network, read-only root).

## Decisions

### D1 — Thread-per-run dispatch, no capacity constant

The pool is replaced by a minimal dispatcher: each actively executing run
gets one OS thread; queued runs get none. There is no source constant for
maximum concurrency — the effective limit is
`min(desired maximum, resource capacity)` recomputed every dispatch cycle,
so capacity grows and shrinks without restarting the coordinator. The
operator slot count (`--jobs N`) is a desired maximum that admission
control still bounds; `--jobs 0` (default) is purely resource-derived.
Completion is signalled through a simple queue; the loop blocks on it while
runs are active and falls back to the existing scan/admit backoff when
idle. Thread cost is one per concurrent run (bounded by resources), never
one per queued task and never thousands of idle threads.

### D2 — Available-resources report with unknown vs exhausted

`resources.report(state_dir)` returns available CPU slots, memory bytes and
disk bytes: cgroup v2/v1 limits minus current usage (never re-subtracting
what `MemAvailable` already nets out), CPU affinity/cpuset when present,
state-directory free space, and a fixed headroom reserve for MCP Lab and
other host processes. Every field may be `None` (unknown) or zero.
Unknown memory degrades conservatively to admitting one run at a time;
known exhaustion admits zero. The coordinator subtracts a reservation
ledger of running and starting runs (their declared budgets) before
comparing against a candidate run's budget, so consumption is counted once.

### D3 — Per-run resource budgets

A queued run may declare a memory requirement at submission time; it is
persisted in the run payload, admitted against the ledger, and passed to
the worker container as its memory limit. The default remains the shared
budget constant, so existing tasks are unchanged. CPU stays one core per
run in this increment; the ledger and container flags share the same
constants so they cannot drift.

### D4 — Adaptive benchmark, store-based accounting

`benchmark_worker_scaling.py` grows an adaptive mode: a controllable
capacity source drives growth, shrink, full exhaustion and recovery while
the coordinator runs; the harness counts verified runs from the SQLite
execution store (completed equals submitted, no duplicates) instead of
trusting the coordinator exit code; concurrent duplicate submissions are
checked for idempotent single runs; coordinator stop and crash are
recovered through the existing scan; client-session scaling and multiple
projects are covered; throughput and p50/p95 are recorded with the exact
Git SHA and image digest.

## Alternatives considered

- **Resizable large pool + semaphore:** still a source constant and idle
  threads; rejected in favour of thread-per-run.
- **asyncio rewrite:** larger blast radius for blocking subprocess work;
  rejected.
- **Separate scheduler service:** rejected — the compact coordinator plus
  SQLite leases already provide the mechanism.

## Risks / trade-offs

- Thread-per-run loses the pool's bounded thread count; the resource
  ledger bounds it by real capacity, and idle threads never exist.
- Unknown resources admitting one run is a deliberate conservative floor;
  diagnostics expose the unknown state rather than hiding it.
- The headroom reserve is a constant; it is documented and measured, not
  tuned per host in this increment.