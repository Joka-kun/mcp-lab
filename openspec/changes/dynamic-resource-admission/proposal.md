# Proposal: Dynamic resource admission without fixed ceilings

## Why

Independent review of the `scale-execution-parallelism` change found
residual architectural ceilings and incomplete resource semantics:

- `MAX_SLOTS = 256` replaced the two-slot ceiling with another source
  constant instead of removing the ceiling.
- `ThreadPoolExecutor` fixes maximum capacity at coordinator startup;
  automatic mode can never grow past the initial pool size and shrinks
  only by idling threads.
- `detected_capacity` clamps to one slot even when memory and disk are
  fully exhausted, so zero-capacity backpressure was unrepresentable.
- Explicit `--jobs N` bypassed admission control entirely.
- The per-run budget is a single global constant; tasks with different
  resource needs cannot be expressed.
- The scaling benchmark measured manual slot counts, not adaptive
  resource management.

## What Changes

- Replace the fixed-size pool with a minimal thread-per-run dispatcher:
  one OS thread per actively executing run (never per queued task), no
  global capacity constant in source. The operator slot count becomes a
  desired maximum that admission control still bounds; automatic mode
  derives it from resources. Capacity may be zero; tasks stay queued.
- Rework the resource controller into an available-resources report
  (CPU slots, memory bytes, disk bytes) that distinguishes unknown from
  exhausted, honours cgroup limits, CPU affinity/cpuset and host
  availability, reserves headroom for MCP Lab and other host processes,
  and is measured on the host that runs the Docker containers. The
  coordinator keeps a reservation ledger of running and starting runs so
  consumption is never double counted.
- Support individual per-run resource budgets: a queued run may declare
  its memory requirement; the dispatcher admits against the real budget
  and the worker container is launched with it.
- Extend `benchmark_worker_scaling.py` into an adaptive-resource
  qualification: capacity growth, shrink, full exhaustion and recovery
  while the coordinator runs; concurrent claiming; coordinator stop and
  crash recovery; large queues; multiple projects; completed-equals-
  submitted accounting taken from the execution store, not the exit
  code; client-session scaling; throughput and p50/p95 latency.
- Remove stale documentation claims about two workers.

## Capabilities

### Modified Capabilities

- local-run-recovery: dynamic dispatch and true zero/exhausted capacity
  semantics with per-run resource budgets.

### New Capabilities

None.

## Impact

- No new dependency, daemon, service or public MCP tool; the coordinator
  stays a single process over SQLite.
- Thread count tracks active runs only; a fully queued backlog spawns no
  threads.
- Archived evidence is not modified; this change carries the correction.