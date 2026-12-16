## Why

The current dispatcher retries deferred work first, but a staggered stream of
single-CPU jobs can keep a two-CPU job from ever fitting. Deferred priority
alone does not provide the fairness promised by local-run-recovery.

## What Changes

- Limit opportunistic backfill for one ready CPU-blocked run when it can
  fit the CPU envelope after the coordinator's own workers drain.
- Recheck queue eligibility before stopping refills and re-evaluate
  resource eligibility every dispatch cycle.
- Allow operators to tune or disable the limit; do not preempt workers or
  change independent Broker admission. Leave backfill unlimited unless the
  operator opts in.

## Capabilities

### Modified Capabilities

- `local-run-recovery`: bound CPU backfill under steady resources.

## Impact

Coordinator and documentation only. No schema, transport, permission,
worker runtime, or process-polling change. Memory and disk contention
continue to use opportunistic backfill; a bounded wait is not guaranteed
for work blocked by external pressure, a changing budget or the Broker.
