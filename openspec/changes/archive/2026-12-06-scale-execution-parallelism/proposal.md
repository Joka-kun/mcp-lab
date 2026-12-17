# Proposal: Scale execution parallelism and operational diagnostics

## Why

The workflow coordinator caps parallel verification at two local slots
(`--jobs {1,2}` in the CLI and `jobs not in (1, 2)` in `work_queue`). That
constant is an artificial ceiling: the host may have many more cores and
gigabytes of RAM, and the queued runs are already serialized per run by
leases and locks. Operators also cannot tell how many clients, queued runs,
active workers and resources the system is actually using, because status
reports no execution accounting and no build identity.

## What Changes

- Replace the fixed one/two slot restriction with an operator-configurable
  slot count (any positive integer up to a generous sanity bound) plus an
  automatic resource-aware mode selected by default.
- Add a compact resource controller: detect cgroup CPU quota, cgroup/host
  memory limits and current usage, and state-directory disk space; derive how
  many runs may execute concurrently from the existing per-run container
  budget (1 CPU, 512 MiB memory, 256 MiB tmpfs). No new service or scheduler.
- Apply admission control before each run start: when capacity is exhausted,
  runs stay queued (backpressure) instead of failing or being lost; freed
  slots refill dynamically from the existing paged queue scan.
- Unify the sequential and two-slot dispatch paths into one pool-based refill
  loop; add graceful shutdown on SIGINT/SIGTERM (active runs finish, the
  worker lock releases, exit status stays meaningful).
- Extend operator diagnostics: report the build Git SHA, SQLite schema
  version and MCP interface version, plus separate counts of queued runs,
  running runs, active worker slots and detected capacity. Connected MCP
  clients remain independent of Docker containers and of each other.
- Measure worker scaling (1/2/4/8 concurrent workers) and concurrent MCP
  client sessions on the deployment host and record raw numbers in the ROADMAP.

## Capabilities

### Modified Capabilities

- local-run-recovery: configurable, resource-aware execution concurrency with
  admission control and graceful shutdown.

### New Capabilities

None.

## Impact

- No new runtime dependency, daemon, container or public MCP tool.
- The per-run container isolation, network isolation and resource limits are
  unchanged; resources are still granted only when a run starts.
- Beads remains the task source of truth; SQLite remains execution state; the
  queue keeps its bounded paged scan.
- The lightweight MCP status snapshot gains cheap SQL-backed accounting
  fields; the build Git SHA is resolved on the operator diagnostic path only.