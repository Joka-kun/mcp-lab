# Design: Developer control plane

## Context

The canonical Core (`server.py`, official MCP SDK) exposes status,
components, workspace, diagnostics, codebase and infrastructure tools. The
engineering cycle lives in application services shared by the CLI:
`beads` (ready/inspect/complete), `orchestrator` (start/resume/retry/
review/run store), `delivery` (publish/reconcile), `projects` and `state`.
Workflow runs are idempotent per `(workspace, request_key)`; Beads-admitted
runs use the key `beads:<task-id>`, so the first submission wins and later
submissions receive the recorded run.

## Decisions

### D1 — Eight typed tools over existing services

`dev_tasks(action=list|claim, ...)`, `dev_context(run_id|task_id)`,
`dev_submit(run_id, ...)`, `dev_results(run_id)`, `dev_queue()`,
`dev_resume(run_id)`, `dev_complete(run_id)` and ready-task listing all call
the same services as the CLI — no business logic is duplicated, no second
server is created, and read-only mode keeps the existing surface. Workspace
and project registration keep the existing typed tools. Schemas stay small
and returned contexts are bounded summaries (statuses, IDs, digests, short
excerpts), never raw logs.

### D2 — Claims carry agent identity, leases and fencing

A claim records `agent_id`, `claimed_at` and the attempt identity on the
run. The Beads request key keeps one run per task, so competing agents
converge on the same run instead of duplicating work; the claim response
identifies the winning agent. An abandoned claim expires after a bounded
lease without agent activity: another agent may reclaim the same run
(transferring ownership, never creating a second run). Any agent activity
(dev_context/dev_submit/dev_results) refreshes the lease. Stale workers are
fenced by the existing attempt identity: a submission whose attempt is no
longer current is rejected, not merged.

### D3 — Fair, non-double-counting admission

Dispatch skips a run that does not fit instead of blocking the queue behind
it, and skipped runs regain priority on the next cycles, so large runs are
neither blocked by small ones nor starved by them. The reservation ledger
subtracts a running task's budget only while the fresh report cannot yet
reflect its container (a bounded report lag); afterwards the report's real
usage is authoritative, eliminating systematic double subtraction of memory
and disk. CPU accounting unifies cgroup quota, affinity and cpuset into one
effective count; cgroup limits are resolved through the coordinator's real
group path (`/proc/self/cgroup`) and combined with Docker-host availability
(the min of the cgroup headroom and host available memory), so a container
coordinator is bounded by its own cgroup and never oversubscribes the host.
Runs may declare individual CPU, memory and timeout budgets; admission uses
them and the worker container is launched with them. The worker lock releases
on every exception path (context-managed lock, try/finally).

### D4 — Immutable build identity

The image build stamps a build-info record (Git SHA passed as a build
argument, product version, MCP contract version, schema version, image
identity when the registry reports it). `lab_status` reports the stamped
record — never a Git subprocess and never the HEAD of an arbitrary checkout.
The operator `doctor` path may still compare a checkout's SHA against the
stamped identity and report drift.

## Alternatives considered

- **A separate developer MCP server:** rejected — one Core, one tool
  surface, shared services.
- **Per-agent SQLite databases:** rejected — one execution state, claims
  coordinate through it.
- **Priority queues with preemption:** rejected — skip-and-continue with
  deferred priority achieves fairness without preempting containers.

## Risks / trade-offs

- Lease expiry could reclaim a run whose agent is slow but alive; the lease
  is refreshed by ordinary agent activity and the window is generous.
- Report-lag accounting is time-bounded, not event-bounded; an extremely
  slow container start could briefly oversubscribe memory by one budget.
- The stamped build SHA depends on the build supplying it; an unstamped
  build reports `unknown` rather than guessing from a checkout.