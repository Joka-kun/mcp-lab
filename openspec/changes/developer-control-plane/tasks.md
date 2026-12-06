# Tasks: Developer control plane

## 1. Developer MCP API

- [x] 1.1 Add the typed developer tools on the existing Core (non-read-only surface): `dev_tasks` (list ready Beads tasks for a workspace), `dev_claim` (atomic claim with agent identity returning the run and the winning agent), `dev_context` (requirements and bounded context for a run or task), `dev_submit` (submit an implementation result — patch path or executor — and run the check), `dev_results` (run status, check outcome and review verdict), `dev_queue` (queued/running counts, active workers, capacity, recent runs), `dev_resume` (resume or retry interrupted work), `dev_complete` (close the Beads task with the verified outcome). Every tool calls the existing application services (beads, orchestrator, run_store, delivery) — no duplicated business logic, no second server. Acceptance: typed contract tests for each tool against fixtures; read-only mode unchanged; returned contexts are bounded summaries.

## 2. Independent agent coordination

- [x] 2.1 Claims record agent identity and attempt; an abandoned claim expires after a bounded lease and another agent can reclaim the same run (ownership transfer, never a duplicate); agent activity refreshes the lease; stale workers are fenced by attempt identity. Acceptance: unit tests for claim/reclaim/refresh/fencing; a concurrency test where several clients with different agent identifiers compete for one Beads task and exactly one run exists with one winning owner.

## 3. Resource controller corrections

- [ ] 3.1 Skip-and-continue dispatch with deferred priority: a run that does not fit no longer blocks the queue behind it and large runs are not starved. Acceptance: a test where a large run behind small runs is dispatched while small runs keep flowing, and a test where repeated skips still lead to dispatch.
- [ ] 3.2 Ledger correctness: subtract a running task's budget only while the fresh report cannot yet reflect its container (bounded report lag); combine the cgroup headroom with Docker-host availability (min), never double-subtract. Acceptance: unit tests for the lag window and the min-combination; a real-cgroup test on the verification host.
- [ ] 3.3 Unify CPU quota, affinity and cpuset into one effective count; resolve cgroup limits through the coordinator's real group path (`/proc/self/cgroup`). Acceptance: parsing tests for quota/affinity/cpuset combinations and nested group paths.
- [ ] 3.4 Per-run CPU, memory and timeout budgets: `start_run` accepts individual budgets, admission uses them, and the worker container is launched with them. Acceptance: submission, admission and container-flag tests.
- [ ] 3.5 The worker lock releases on every exception path and coordinator exit leaves no uncontrolled active operations. Acceptance: an exception-injection test proving the lock releases and in-flight runs are accounted.

## 4. Immutable build identity

- [ ] 4.1 Stamp the build identity (Git SHA build argument, product version, MCP contract version, schema version, image identity when reliably available) into the distribution; `lab_status` reports it without a Git subprocess; `doctor` compares a checkout SHA against the stamp and reports drift. Acceptance: status/doctor tests; the image build stamps the SHA; no per-status Git call.

## 5. MCP connection qualification

- [ ] 5.1 Diagnose the ChatGPT tunnel `lab_status` failure (tunnel-client unavailable for 300 s) to its actual cause on the mini-PC; verify connection recovery, restart correctness, state preservation, published MCP schema currency, Developer API availability and multiple independent clients. Record findings honestly; change the deployment only with operator permission.

## 6. Closure

- [ ] 6.1 Full unit/integration suite and strict OpenSpec validation at the qualification SHA; extend the existing benchmarks (no parallel test infrastructure) for concurrent real-task claiming and heterogeneous budgets; update README/ROADMAP; record remaining external blockers.