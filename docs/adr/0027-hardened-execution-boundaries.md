# ADR 0027 — Hardened execution boundaries: mandatory broker, independent admission, checkout provenance

- **Status:** Accepted for execution security; deployment placement is under proposed ADR 0028
- **Date:** 2026-12-07

## Context

The qualified broker topology (PR #177) left three traversal gaps: execution
fell back to direct Docker whenever `MCP_LAB_BROKER_SOCKET` was absent, the
broker enforced only per-worker limits, and the supplied workspace ID was
trusted for path confinement without proving checkout provenance. A hardened
deployment must not depend on the coordinator behaving correctly.

## Decision

- **Mandatory hardened mode.** `MCP_LAB_EXECUTION_MODE` resolves container
  execution; broker mode is the default and the deployment template selects
  it explicitly. A missing socket or an unreachable broker is an explicit
  failure — never a fallback. Direct Docker execution requires the
  explicitly selected local development mode (`direct`). There is no implicit
  transition between modes.
- **Independent aggregate admission inside the broker.** Atomic reservations
  against broker-owned totals (concurrent workers, CPU, memory, PIDs) in the
  existing broker SQLite store (`broker_reservations`). Reservations are
  released exactly once on completion, failure, cancellation and timeout, and
  reconciled as orphaned on restart. The broker refuses over-budget requests
  even against an unbounded coordinator. This is resource admission, not a
  second scheduler: task selection and queues stay with the Core coordinator.
  prove its provenance against Git-provenance forgery with four groups of
  bounded fixed-argv signals: the checkout must be shaped exactly like the
  coordinator's depth-1 staging fetch (shallow history, no remotes, no
  foreign object store via alternates); its recorded fetch source
  (`.git/FETCH_HEAD`) must reference the registered workspace root and its
  recorded commit must equal HEAD; the HEAD commit must exist both in the
  checkout's own store and in the registered workspace object store; and
  every difference from HEAD must be a staged index change (the candidate
  is applied with `git apply --index`); and the checkout's tree must equal
  the per-attempt verified tree the Core declares in the request
  (`expected_tree`, mandatory — the declaration is part of the audited
  request digest). An adversarial probe confirmed refusals for forged fetch
  provenance, recorded-commit mismatch, tampered HEAD metadata, borrowed
  object stores, forged worktree content, cross-project content under
  rewritten provenance, missing or malformed tree declarations, patches
  changed after fixation, another attempt's checkout under a different
  declaration, and staging mutations in the probe-to-copy window. The
  workspace ID alone is never sufficient proof. Content is then pinned by a
  broker-private staging copy whose HEAD/tree/status triple must equal the
  original at staging time, match the declared tree and satisfy the
  staged-only invariant; the worker mounts the frozen copy, so substitution
  between probe and Docker bind mount fails closed.
  **Trust boundary:** staged content is created only by the Core, and no MCP
  tool exposes a checkout or staging path to a client — reaching a staging
  directory requires Core compromise or host access at the Core/broker uid,
  which is a host-level compromise outside this boundary. The remaining
  structural limit is correspondingly narrow: a compromised Core can
  declare a forged tree, because the intended candidate is known only to
  the Core; the declaration is audited per attempt, and containment is the
  isolated worker plus the frozen verified copy. No snapshot or versioning
  system is added; Git remains the foundation.
- **Temporary host adapter, not the production placement decision.** The
  worker bind-mount paths must be identical on the Docker host and inside
  Core/Broker; a Compose sidecar can satisfy this with explicit same-path
  binds. The systemd unit in `deploy/mcp-lab-broker.service` preserves the
  existing non-root UID 65532 and metadata-only Git ACL for development
  qualification, but it does not satisfy the strict Docker-only requirement
  and must not be installed as a production MCP Lab dependency. Rootless
  socket access, mapped UID/GID and Git metadata ACLs for a Compose Broker
  are proposed separately in [ADR 0028](0028-docker-only-rootless-broker-sidecar.md).

## Consequences

- The hardened Core cannot execute Docker workers directly under any
  configuration drift; misconfiguration fails closed and is visible.
- The broker protects the host aggregate budget by itself; the coordinator
  ledger remains an optimization, not a security control.
- Cross-project checkout substitution is refused at the broker boundary.
- The current host service template is an unqualified adapter only. A
  Docker-only Compose Broker is not accepted until the rootless identity,
  socket-restart, metadata-only ACL, worker, publication and rollback checks
  in ADR 0028 pass on the target deployment host. The live deployment remains untouched.
- Measured overhead per worker start: binding probe ~1.3 ms median,
  reservation round-trip ~0.1 ms median — negligible against container
  startup (seconds).
