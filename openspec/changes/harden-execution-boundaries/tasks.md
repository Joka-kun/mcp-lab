# Implementation Tasks

## 1. Hardened execution mode

- [x] 1.1 Resolve the execution mode from `MCP_LAB_EXECUTION_MODE` with broker as the fail-closed default.
- [x] 1.2 Raise an explicit configuration error when broker mode lacks a socket or the broker is unreachable; never fall back to direct Docker.
- [x] 1.3 Keep direct Docker execution behind the explicitly selected local development mode.
- [x] 1.4 Verify every container execution entry point routes through the mode resolution (orchestrator dispatch is the single container path; the broker's own backend launch is the boundary itself).
- [x] 1.5 Add regression tests for default, explicit direct, invalid value, missing socket and unreachable broker.

## 2. Independent aggregate admission

- [x] 2.1 Add broker-owned aggregate budgets (concurrent workers, CPU, memory, PIDs) to the broker configuration and CLI.
- [x] 2.2 Reserve atomically (`BEGIN IMMEDIATE`) before recording any intent; refuse over-budget requests without leaving state behind.
- [x] 2.3 Release reservations exactly once on completion, launch failure, cancellation and timeout; repeated release is a no-op.
- [x] 2.4 Reconcile every persisted reservation as orphaned on broker restart.
- [x] 2.5 Add unit and real-runtime tests: extra concurrent worker refused, budget recovery, no leaks, crash with a held reservation.

## 3. Workspace-to-checkout binding

- [x] 3.1 Require a standalone Git checkout whose HEAD commit exists in the registered workspace object store.
- [x] 3.2 Refuse symlinked `.git`, non-repository directories and foreign checkouts with a typed binding error.
- [x] 3.3 Keep Local/Remote/Hybrid compatibility (all attempt checkouts are staged from the registered root).
- [x] 3.4 Add positive and negative security tests plus real-runtime qualification.

## 4. Production topology templates

- [x] 4.1 Select broker execution in the Compose template and bind the broker socket directory.
- [x] 4.2 Document and template the identical-path host layout requirement and the host broker service unit.
- [x] 4.3 Keep the Core container free of any Docker socket mount (asserted by tests).

## 5. Binding strengthening (final security closure)

- [x] 5.1 Verify the recorded fetch source (`.git/FETCH_HEAD`) references the registered workspace root.
- [x] 5.2 Pin worker source content through a broker-private staging copy verified by the HEAD/tree/status triple.
- [x] 5.3 Refuse substitution detected during staging; the worker never mounts the coordinator-owned directory.
- [x] 5.4 Clean orphaned staging copies during broker reconciliation.
- [x] 5.5 Add parallel-request budget race and TOCTOU regression tests.
- [x] 5.6 Qualify the hardened topology end to end without root (host broker + Core container, identical-path binds).

## 6. Provenance-forgery resistance (pre-closure verification)

- [x] 6.1 Adversarial probe: forged FETCH_HEAD, tampered HEAD metadata, borrowed object store via alternates, forged HEAD/index, same commit with different content, cross-project content under rewritten provenance.
- [x] 6.2 Minimal fix: require the depth-1 staging shape (shallow, no remotes, no alternates), a recorded fetch commit equal to HEAD, the HEAD object present in the checkout's own store, and staged-only differences from HEAD.
- [x] 6.3 Regression tests per attack class plus a boundary test pinning the documented residual (deliberately staged forgery).
- [x] 6.4 Re-run the real-runtime qualifications (worker, hardening, end-to-end topology) after the fix.

## 7. Per-attempt tree authorization (attack #7 closure)

- [x] 7.1 Establish the exact cause and threat model: staged content is Core-created; no MCP tool exposes a checkout or staging path; attack #7 requires Core compromise or host access at the Core/broker uid.
- [x] 7.2 Mandatory `expected_tree` declaration per attempt; the broker verifies the checkout tree against it and re-verifies the staging copy.
- [x] 7.3 Re-check the staged-only invariant on the broker-owned copy so probe-to-copy mutations fail closed.
- [x] 7.4 Negative/positive tests for the brief's ten scenarios plus regression updates; re-run the real-runtime qualifications.
