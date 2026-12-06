# Tasks: Dynamic resource admission without fixed ceilings

## 1. Dynamic dispatch

- [ ] 1.1 Replace the startup-sized `ThreadPoolExecutor` with a thread-per-run dispatcher: one thread per actively executing run, none for queued runs, no capacity constant in source (`MAX_SLOTS` removed). The operator slot count is a desired maximum that admission still bounds; capacity may be zero. Acceptance: no pool-size constant remains; a backlog larger than any prior ceiling dispatches purely by resources; explicit `--jobs N` is capped by capacity; idle coordinators spawn no threads; existing lock/backoff/recovery behaviour is preserved; the pool-based tests are replaced by dispatcher tests that do not enshrine a fixed ceiling.

## 2. Resource controller completion

- [ ] 2.1 Rework `detected_capacity` into an available-resources report: CPU slots (cgroup quota, then affinity/cpuset, then core count), memory bytes (cgroup limit minus current usage, else `MemAvailable`, never double-subtracted), disk bytes, each possibly `None` (unknown) or zero, minus a documented headroom reserve for MCP Lab and other host processes. Exhaustion admits zero runs; unknown memory degrades conservatively to one run at a time. Acceptance: parsing and semantics tests for v2/v1/affinity/unknown/exhausted/reserve; the CLI `lab_status` worker capacity reflects the new semantics.
- [ ] 2.2 Add the reservation ledger: the coordinator subtracts running and starting runs' budgets before admitting a candidate, so consumption is counted once and scale-up/scale-down happens without restart. Acceptance: unit tests showing a shrinking capacity stops refills, a growing capacity resumes dispatch, and no run is double counted.

## 3. Per-run resource budgets

- [ ] 3.1 Let a queued run declare its memory requirement at submission: persist it, admit against it and launch the worker container with it; default stays the shared budget constant. Acceptance: submission test, container-flag test, admission test with two different budgets; documentation updated.

## 4. Adaptive qualification

- [ ] 4.1 Extend `benchmark_worker_scaling.py`: controllable capacity source driving growth, shrink, full exhaustion and recovery while the coordinator runs; completed-equals-submitted accounting from the SQLite execution store (no duplicates, no losses) instead of the exit code; concurrent duplicate submission idempotency; coordinator stop and crash recovery; large queues; multiple projects; client-session scaling; throughput and p50/p95 with exact Git SHA and image digest. Acceptance: the extended benchmark runs on the mini-PC with zero failures and the raw report is recorded on the ROADMAP with the qualification SHA.

## 5. Closure

- [ ] 5.1 Full unit/integration suite and strict OpenSpec validation at the qualification SHA; remove stale two-worker documentation claims; update ROADMAP honestly, including any remaining external blockers.