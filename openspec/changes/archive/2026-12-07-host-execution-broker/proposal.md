# Proposal: Host Execution Broker

## Why

The production Core container is deliberately hardened (`network_mode: none`,
`read_only`, `cap_drop: ALL`, no Docker socket, no project mounts). It can
manage tasks, state, policy and queues, but it cannot safely execute the
isolated Docker workers that run engineering checks, and the current
coordinator path launches those workers directly against
`unix:///var/run/docker.sock` from wherever the orchestrator runs. That
leaves a gap between the hardened control plane and the execution path: the
Developer tools answer, but a production-shaped Core cannot launch a worker
without being handed the Docker socket (which the architecture forbids) or
losing its hardening.

The operator has confirmed the target architecture: a separate **Host
Execution Broker** reached over a local Unix Domain Socket, with isolated
**Docker Workers** per task. This change builds that execution loop while
keeping the Core hardened and reusing the qualified primitives (Beads 1.3.4
ownership/attempt fencing, SQLite state/audit, MCP interface v3, the shared
bounded process runner, and the already-hardened container flags).

## What changes

- A new **Host Execution Broker** service: a separate, non-root process that
  listens on a Unix Domain Socket and exposes a minimal typed API
  (`worker.start`, `worker.status`, `worker.cancel`, `worker.result`,
  `health`). It performs per-request authorization (OS-level socket access
  and peer identity, plus operation/workspace/image/path/limit checks),
  launches and supervises Docker workers through a fixed argv template,
  enforces resource limits, audits every operation, supports cancellation,
  and recovers in-flight work after a crash.
- The coordinator's Docker execution path is delegated to the broker through
  a client; the existing hardened container launch logic becomes the
  broker's execution backend rather than a parallel mechanism.
- Docker workers keep their isolation contract (per-task container, scoped
  read-only checkout plus a disposable work area, no network, resource
  limits, destroyed after completion, bounded verifiable result).
- The Core stays hardened: no Docker socket, no arbitrary host filesystem
  access, no arbitrary shell. Worker work areas are staged under a shared
  execution root that both Core and the broker are scoped to.

## Impact

- Affected specs: new `host-execution-broker` (ADDED requirements) and
  `local-run-recovery` (MODIFIED "Offline Docker execution" to route through
  the broker while preserving its isolation scenario).
- Affected code: new `mcp_lab.broker` (service + client + CLI), a refactor of
  `mcp_lab.docker_worker` into the broker's execution backend, and the
  coordinator's Docker launch path delegating to the broker client.
- No new runtime dependency, no alternative orchestrator, no change to the
  qualified ownership/attempt-fencing or the run schema.
- Production wiring (a shared execution-root volume and the broker service in
  the Compose topology) is prepared but only connected after successful
  qualification, per the mission's execution order.