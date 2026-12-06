# Proposal: Developer control plane — MCP engineering API and agent coordination

## Why

The engineering cycle (tasks → claim → implement → verify → review → deliver
→ complete) is reachable today only through the local CLI. AI clients
(ChatGPT, Codex, other MCP agents) can observe status but cannot drive the
cycle: there is no typed MCP surface for ready tasks, atomic claiming,
context, result submission, checks, results, queue/worker visibility,
resume or completion. Agent coordination also lacks identity: a claim does
not record which agent owns it, an abandoned claim never expires, and stale
workers are not fenced beyond the attempt digest check.

Independent review additionally found residual resource-controller gaps:
head-of-line blocking behind a large run, starvation of large runs, memory
and disk potentially double-subtracted between the fresh host report and the
reservation ledger, CPU quota/affinity/cpuset not unified, cgroup paths not
resolved through the coordinator's actual group, and the coordinator's
cgroup mistaken for the Docker host's resources.

## What Changes

- Add a minimal typed MCP developer surface on the existing Core (no second
  server, no duplicated business logic — every tool calls the same
  application services the CLI uses): ready-task listing, atomic claim with
  agent identity, requirements/context retrieval, implementation-result
  submission, check execution, run/review results, queue and active-worker
  visibility, resume of interrupted work, and objective task completion.
  Workspace/project registration keeps using the existing typed tools.
- Record the claiming agent and attempt on every claim; expire abandoned
  claims so another agent can take over the same run (reclaim, not
  duplicate); refresh the lease on agent activity; fence stale workers by
  the existing attempt identity.
- Fix the resource controller: skip-and-continue dispatch with deferred
  priority removes head-of-line blocking and starves no large run; the
  reservation ledger stops double-subtracting memory and disk already
  reflected in the fresh report; CPU quota, affinity and cpuset are unified;
  cgroup limits are resolved through the coordinator's real group path and
  combined with Docker-host availability; runs may declare individual CPU,
  memory and timeout budgets admitted against real resources; the worker
  lock releases on every exception path.
- Bake an immutable build identity (Git SHA, product version, MCP contract
  version, schema version, image identity when reliably available) into the
  distribution; `lab_status` reports it without a Git subprocess.
- Diagnose the ChatGPT tunnel `lab_status` failure (tunnel-client
  unavailable for 300 s) to its actual cause before changing anything.

## Capabilities

### New Capabilities

- developer-control-plane: the typed MCP engineering-cycle interface and
  independent-agent coordination contract.

### Modified Capabilities

- local-run-recovery: fairness, ledger correctness, unified CPU accounting
  and per-run budgets in admission control.
- developer-ecosystem: immutable build identity reporting.

## Impact

- No new dependency, daemon, service or separate developer server; the
  canonical Core keeps its single tool surface (read-only mode unchanged).
- Tool schemas stay small; returned contexts are bounded summaries, never
  raw logs or full file contents.
- Hosted CI and Secret Scan remain the external release gate.