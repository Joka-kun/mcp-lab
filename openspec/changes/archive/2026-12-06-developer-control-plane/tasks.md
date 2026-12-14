# Tasks: Developer control plane

## 1. Developer MCP API

- [x] 1.1 Add the typed developer tools on the existing Core (non-read-only surface): `dev_tasks` (list ready Beads tasks for a workspace), `dev_claim` (atomic claim with agent identity returning the run and the winning agent), `dev_context` (requirements and bounded context for a run or task), `dev_submit` (submit an implementation result — patch path or executor — and run the check), `dev_results` (run status, check outcome and review verdict), `dev_queue` (queued/running counts, active workers, capacity, recent runs), `dev_resume` (resume or retry interrupted work), `dev_complete` (close the Beads task with the verified outcome). Every tool calls the existing application services (beads, orchestrator, run_store, delivery) — no duplicated business logic, no second server. Acceptance: typed contract tests for each tool against fixtures; read-only mode unchanged; returned contexts are bounded summaries.

## 2. Independent agent coordination

- [x] 2.1 Claims record agent identity and attempt; an abandoned claim expires after a bounded lease and another agent can reclaim the same run (ownership transfer, never a duplicate); agent activity refreshes the lease; stale workers are fenced by attempt identity. Acceptance: unit tests for claim/reclaim/refresh/fencing; a concurrency test where several clients with different agent identifiers compete for one Beads task and exactly one run exists with one winning owner.

## 3. Resource controller corrections

- [x] 3.1 Skip-and-continue dispatch with deferred priority: a run that does not fit no longer blocks the queue behind it and large runs are not starved. Acceptance: a test where a large run behind small runs is dispatched while small runs keep flowing, and a test where repeated skips still lead to dispatch.
- [x] 3.2 Ledger correctness: subtract a running task's budget only while the fresh report cannot yet reflect its container (bounded report lag); combine the cgroup headroom with Docker-host availability (min), never double-subtract. Acceptance: unit tests for the lag window and the min-combination; a real-cgroup test on the verification host.
- [x] 3.3 Unify CPU quota, affinity and cpuset into one effective count; resolve cgroup limits through the coordinator's real group path (`/proc/self/cgroup`). Acceptance: parsing tests for quota/affinity/cpuset combinations and nested group paths.
- [x] 3.4 Per-run CPU, memory and timeout budgets: `start_run` accepts individual budgets, admission uses them, and the worker container is launched with them. Acceptance: submission, admission and container-flag tests.
- [x] 3.5 The worker lock releases on every exception path and coordinator exit leaves no uncontrolled active operations. Acceptance: an exception-injection test proving the lock releases and in-flight runs are accounted.

## 4. Immutable build identity

- [x] 4.1 Stamp the build identity (Git SHA build argument, product version, MCP contract version, schema version, image identity when reliably available) into the distribution; `lab_status` reports it without a Git subprocess; `doctor` compares a checkout SHA against the stamp and reports drift. Acceptance: status/doctor tests; the image build stamps the SHA; no per-status Git call.

## 5. MCP connection qualification

- [x] 5.1 Diagnose the ChatGPT tunnel `lab_status` failure (tunnel-client unavailable for 300 s) to its actual cause on the deployment host; verify connection recovery, restart correctness, state preservation, published MCP schema currency, Developer API availability and multiple independent clients. Record findings honestly; change the deployment only with operator permission.

  Findings (2026-12-06, read-only diagnosis on the deployment host):
  - Actual cause: no tunnel-client process is running. The persistent
    `home-lab-mcp-tunnel.service` unit was removed after the 2026-11-26
    hosted test (which itself failed with `listen tcp 127.0.0.1:8080:
    bind: address already in use`); the 2026-12-05 qualification used
    transient systemd user services (`mcplab-cloud-proof-*`,
    `mcplab-v22-proof-*`) that were stopped and removed after the proof.
    Nothing maintains the hosted tunnel connection, so the ChatGPT-side
    call fails with "tunnel-client unavailable for 300 s". A restart
    would not fix it; a persistent deployment is required.
  - The only tunnel-client binary on the host is `~/.local/bin/
    tunnel-client` 0.0.20; the qualified pin 0.0.22 lived in the removed
    transient proof directory. `CONTROL_PLANE_API_KEY` is not in any
    persistent environment file.
  - `~/.config/tunnel-client/mcp-lab.yaml` (2026-12-05) targets
    `tunnel_6b11370a…` and the MCP compose at
    `$MCP_LAB_PROJECTS_ROOT/Home_Lab`; health port 8080 is now free.
  - The 2026-12-05 journal shows control-plane 503 "Tunnel routing
    placement is unavailable" with correct client-side exponential
    backoff — hosted-side instability was observed and handled.
  - The live MCP server `mcp-lab-live-mcp-1` is healthy (doctor passes,
    state ready) but its image predates the current tool surface: no
    schema/build stamp in status and 15 tools instead of 23, so the
    Developer API is not yet published through the tunnel.
  - Deployment restored with operator permission (2026-12-06): pinned
    tunnel-client 0.0.22 installed (checksum-verified, 0.0.20 retained as
    backup), `CONTROL_PLANE_API_KEY` stored in a 600-mode EnvironmentFile,
    persistent `home-lab-mcp-tunnel.service` created, enabled and lingered.
    The live MCP image was rebuilt from the current checkout with the build
    SHA stamp; the recreated server exposes 23 tools (17 read-only) with the
    eight `dev_*` Developer tools, and `lab_status` reports the stamped
    build SHA. Restart and SIGKILL auto-restart verified (ready again);
    state is preserved on the bind-mounted volume.

## 6. Closure

- [x] 6.1 Full unit/integration suite and strict OpenSpec validation at the qualification SHA; extend the existing benchmarks (no parallel test infrastructure) for concurrent real-task claiming and heterogeneous budgets; update README/ROADMAP; record remaining external blockers.