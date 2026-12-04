# Roadmap

## Phase 1 — Foundation
- [x] Create the private repository.
- [x] Define product principles and initial module boundaries.
- [x] Establish version and compatibility manifests.
- [ ] Enable CI manifest validation and secret scanning.
- [ ] Complete read-only source/runtime inventory.

## Phase 2 — Core contracts
- [ ] Define platform configuration schema.
- [ ] Define MCP server, tool, permission and audit contracts.
- [ ] Define health, readiness and telemetry conventions.
- [ ] Select the first minimal vertical slice.

## Phase 3 — First integrated runtime
- [ ] Implement the gateway-to-tool execution path.
- [ ] Add authentication and deny-by-default policy.
- [ ] Add structured logs, traces and audit events.
- [ ] Pass contract and failure-mode tests.

## Phase 4 — Context and agents
- [ ] Integrate memory through a versioned adapter.
- [ ] Add bounded agent orchestration and task lifecycle.
- [ ] Add cancellation, timeouts and resource budgets.
- [ ] Test stale-context and partial-failure behavior.

## Phase 5 — Operations and release
- [ ] Add reproducible deployment definitions.
- [ ] Add read-only inventory and diagnostics.
- [ ] Test backup restoration and rollback.
- [ ] Produce the first qualified release.

No phase automatically authorizes changes to live infrastructure.
