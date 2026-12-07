# ADR 0027 — Hardened execution boundaries: mandatory broker, independent admission, checkout provenance

- **Status:** Accepted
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
  is applied with `git apply --index`). An adversarial probe confirmed
  refusals for forged fetch provenance, recorded-commit mismatch, tampered
  HEAD metadata, borrowed object stores, forged worktree content and
  cross-project content under rewritten provenance. The workspace ID alone
  is never sufficient proof. Content is then pinned by a broker-private
  staging copy whose HEAD/tree/status triple must equal the original at
  staging time; the worker mounts the frozen copy, so substitution between
  probe and Docker bind mount fails closed. A deliberately staged forgery
  with an authentic HEAD remains the documented structural boundary: the
  intended candidate is known only to the Core, and containment is the
  isolated worker plus the frozen verified copy; a compromised coordinator
  sharing the broker's uid is a host-level compromise outside this
  boundary. No snapshot or versioning system is added; Git remains the
  foundation.
- **Host broker service, identical-path convention.** Worker bind mounts must
  resolve to the same paths on the host and inside the Core container, which
  a containerized broker cannot guarantee. The broker therefore runs as a
  deployment-host service (`deploy/mcp-lab-broker.service`) and the Compose
  templates use identical-path state and socket-directory binds.

## Consequences

- The hardened Core cannot execute Docker workers directly under any
  configuration drift; misconfiguration fails closed and is visible.
- The broker protects the host aggregate budget by itself; the coordinator
  ledger remains an optimization, not a security control.
- Cross-project checkout substitution is refused at the broker boundary.
- The production deployment migration (host layout preparation + service
  installation) is an operator decision; the live deployment is untouched by
  this record.
- Measured overhead per worker start: binding probe ~1.3 ms median,
  reservation round-trip ~0.1 ms median — negligible against container
  startup (seconds).
