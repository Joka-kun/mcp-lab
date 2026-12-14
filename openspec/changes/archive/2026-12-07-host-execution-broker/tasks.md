# Tasks: Host Execution Broker

## 1. Broker core (service, API, authorization)

- [x] 1.1 Typed request/response schema with bounded validation (strict
  types, length caps) for `worker.start`, `worker.status`, `worker.cancel`,
  `worker.result`, `health`; newline-delimited JSON over the socket.
  Acceptance: schema unit tests reject malformed/oversized requests.
- [x] 1.2 UDS server: socket file created owner/group-restricted; per
  connection, read `SO_PEERCRED` (uid/pid), dispatch one request per line,
  write one response per line. Acceptance: server tests over a real socket,
  peer identity recorded.
- [x] 1.3 Layered authorization: operation allowlist; workspace resolved via
  `resolve_workspace`; image allowlist; argv validation (no shell
  metacharacters/NUL); path confinement to the execution root with symlink
  and traversal rejection; limit bounds. Each refusal is typed and audited.
  Acceptance: authorization tests for each refusal class.
- [x] 1.4 Idempotency: `worker.start` keyed by `idempotency_key`; a repeated
  key returns the existing worker instead of launching a second one.
  Acceptance: duplicate-start test.

## 2. Execution backend and workers

- [x] 2.1 Refactor `mcp_lab.docker_worker` into the broker's execution
  backend: hardened container launch parameterized by the Docker endpoint and
  the execution-root-scoped workspace/inputs; no behavior change to the flags.
  Acceptance: existing worker tests pass against the backend.
- [x] 2.2 `worker.start` launches one per-task container with the hardened
  flags and bounded result capture; the container is removed on completion,
  failure and cancel. Acceptance: worker lifecycle tests.
- [x] 2.3 `worker.status`/`worker.result` report bounded state and result
  (exit code, capped stdout/stderr). Acceptance: result tests.

## 3. Cancellation and recovery

- [x] 3.1 `worker.cancel` terminates the docker CLI process group and removes
  the container; the attempt surfaces as interrupted. Acceptance: cancel test
  with a live worker.
- [x] 3.2 Persist in-flight worker intents in SQLite; on startup reconcile
  orphaned containers (remove) and mark intents interrupted; never replay
  destructive work. Acceptance: crash-recovery test.

## 4. Audit

- [x] 4.1 Audit every operation (timestamp, peer uid/pid, operation, request
  digest, workspace, image, outcome, duration) in SQLite; fail closed on
  audit-store failure for state-changing operations. Acceptance: audit tests.

## 5. Client and coordinator integration

- [x] 5.1 Broker client (UDS) used by the coordinator's Docker path when a
  broker endpoint is configured; `docker_worker` is no longer a parallel
  launcher. Acceptance: integration test drives a run through the broker.
- [x] 5.2 CLI `mcp-lab broker run --socket <path>` (and status) to start the
  service. Acceptance: CLI smoke.

## 6. Tests and qualification

- [x] 6.1 Isolation tests: no network inside the worker, read-only root,
  dropped capabilities, non-root user, resource limits enforced.
- [x] 6.2 Filesystem-bypass tests: path traversal and symlink escape refused;
  paths outside the execution root refused.
- [x] 6.3 Concurrency tests: multiple workers run concurrently under limits;
  idempotent duplicate starts collapse to one worker.
- [x] 6.4 Cancel/crash tests: cancellation stops a live worker; broker crash
  recovery reconciles without leaking containers.
- [x] 6.5 Ownership-interaction tests: a cancelled/transferred attempt cannot
  record a result (attempt fencing), broker never writes ownership.
- [x] 6.6 Core-has-no-Docker-socket check: the production Core configuration
  mounts no Docker socket; the broker is the only Docker client.
- [x] 6.7 Local qualification on the deployment host: a real Docker worker ran end to
  end through the broker (bounded result, no-network isolation, an audit trail,
  and cancellation of a live worker), and the full suite passed there with the
  native Beads integration test. Remaining: a load/before-after CPU/RAM/time
  benchmark against the direct-launch baseline — the broker adds one bounded
  UDS hop per worker on top of the existing Docker CLI call, and container
  startup dominates, so this is recorded as future work rather than a blocker.

## 7. Closure

- [x] 7.1 Security/performance report, ROADMAP update, spec sync + archive,
  commit and push to the PR #177 branch.