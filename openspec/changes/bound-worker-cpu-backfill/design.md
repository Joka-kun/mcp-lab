## Decision

Keep one in-memory priority candidate and a counter for how many additional
runs this coordinator may start while the candidate is blocked. Use the same
non-preemptive scheduling and completions queue: an idle slot can wait for
running bounded checks, but no process is interrupted or assigned above its
limits.

Only choose a candidate blocked by CPU: memory, disk and a slot must
already fit, and the request must fit within remaining CPU plus the
coordinator's active CPU reservations, capped by the active host and Broker
budgets. The latter is a necessary estimate, not a promised idle allocation:
the candidate loses protected priority if the estimate or other resource
constraints change. No memory headroom is inferred from reserved bytes.

Read current SQLite queue eligibility only when approaching a drain, not for
each budget comparison. Completed, canceled, backed-off, and currently
running requests cannot suppress new admissions. Locked workflow checks and
the Broker's admission transaction remain authoritative. There is no
persisted scheduler metadata: restarting the coordinator resets the counter.

## Operational tradeoff

With the suggested opt-in limit of eight additional starts, a CPU-wide run
eventually gets capacity from this coordinator under stable limits and finite
active checks. A refill may intentionally leave some CPUs idle while the
remaining checks finish. The default of zero preserves unlimited
opportunistic backfill and maximizes use of available slots.
The backfill bound is a count of newer starts, not a bound in seconds.
