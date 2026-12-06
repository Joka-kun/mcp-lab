# Design: Scale execution parallelism and operational diagnostics

## Context

`orchestrator.work_queue` is the single coordinator: one process per state
directory guarded by `worker.lock`, draining `run_store.recoverable_ids()`
(bounded paged scan of queued/running runs) into a `ThreadPoolExecutor`.
Today the executor accepts only `jobs` in `{1, 2}`; each started run executes
one Docker worker container with `--memory=512m --cpus=1 --pids-limit=64`
and a 256 MiB tmpfs, no network, read-only root. Runs are serialized per run
by existing locks/leases, and a replacement coordinator recovers running
attempts through the same paged scan. Clients (MCP stdio sessions) are
independent of containers: every client owns its session process and shares
only the SQLite execution state.

## Decisions

### D1 — One dispatch path, configurable slot count

`work_queue(jobs=…)` accepts `0` (automatic) or any integer in `1..256`;
the value is validated once and the pool-based refill loop (`FIRST_COMPLETED`
plus resubmission for each completion) becomes the only dispatch path. The
sequential special case is removed: one slot is simply a pool of one. The
256 bound is a sanity guard against operator typos, not a parallelism policy;
the effective concurrency in automatic mode is resource-derived and may be
lower.

### D2 — Compact resource controller, not a scheduler

A single internal module (`resources.py`) derives capacity from primary
sources only: cgroup v2 (`cpu.max`, `memory.max`, `memory.current`), cgroup
v1 fallbacks, `MemAvailable` from `/proc/meminfo`, and `statvfs` on the state
directory. Per-run demand is the existing container budget (1 CPU, 512 MiB
memory, 256 MiB tmpfs, checkout disk). Capacity is
`min(cpu_slots, memory_slots, disk_slots)`, clamped to at least one slot;
unreadable sources fall back conservatively (one slot). The controller
reserves no resources between runs: capacity is re-read when a slot is
refilled, so scale-up and scale-down happen without losing tasks. No Redis,
no broker, no extra daemon, no planner.

### D3 — Admission control as backpressure

Before submitting a run into a freed slot, the coordinator asks the capacity
probe whether one more run fits (current usage plus the per-run budget
against the detected limits). When it does not fit, the scan simply does not
dispatch; queued runs stay `queued` and the next refill re-probes. Runs are
never failed or dropped for lack of transient resources.

### D4 — Graceful shutdown

SIGINT/SIGTERM set a stop flag: no new run is dispatched, in-flight runs run
to completion, the pool shuts down, the worker lock releases and the exit
code reflects observed failures. Crash recovery is unchanged: a killed
coordinator leaves running attempts for the next scan (`recoverable_ids`
already includes `running`), exactly as before.

### D5 — Diagnostics without hot-path cost

`lab_status_snapshot` gains cheap SQL-backed accounting (queued count,
running count) and the schema version constant; the MCP interface version is
a module constant. The build Git SHA is resolved by a bounded `git rev-parse`
only on the operator diagnostic path (`mcp-lab doctor`), never in the
lightweight MCP status. Connected-client count is reported as a property of
the session (the server knows its own session), while queue/worker accounting
is global through SQLite; clients never contend for container slots unless
they start runs.

### D6 — Single source of per-run budget

`docker_worker.launch` keeps emitting the same container options, but the
budget numbers live in `resources.py` so capacity detection and the container
flags cannot drift apart.

## Alternatives considered

- **A resident worker pool with a broker (Redis/queue service):** rejected —
  SQLite transactions already provide atomic claim, leases and recovery; a
  broker adds a daemon without new capability.
- **One container per queued task:** rejected — resources must be granted
  only when work starts; the pool reuses one coordinator and starts containers
  on demand.
- **Dynamic per-run CPU/memory tuning:** rejected for now — the fixed budget
  keeps admission control simple and matches the measured workload; revisit
  with evidence.
- **Hash-ring or priority scheduling across projects:** rejected — FIFO by
  rowid is fair for the current single-coordinator model; project interleave
  can be added later without changing the contract.

## Risks / trade-offs

- Automatic capacity on unusual hosts (missing cgroup files, containers
  without `/proc/meminfo`) degrades conservatively to one slot; this is
  visible in diagnostics, not silent.
- Higher slot counts increase peak host memory linearly with the budget;
  admission control bounds it by the detected limits.
- The `--jobs` CLI default changes from `1` to automatic; operators who want
  the old behaviour pass `--jobs 1`.