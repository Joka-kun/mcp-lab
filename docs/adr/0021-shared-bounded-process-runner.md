# ADR 0021: Share bounded native process supervision

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

Codebase Memory owns its graph and native CLI, while MCP Lab owns workspace validation, freshness receipts and access gating. The Codebase Memory adapter already has a bounded subprocess runner with concurrent pipe draining and process-group cleanup. OpenSpec also needs the same process-safety guarantees. Maintaining independent implementations creates duplicated lifecycle code and allows timeout, output-limit and descendant-cleanup behavior to drift.

## Decision

1. Provide one internal `mcp_lab._process` runner for trusted, pinned upstream executables.
2. Require an explicit argv sequence, cwd, environment mapping and finite deadline. Never invoke a shell.
3. Drain stdout and stderr concurrently and enforce either a total output cap, per-stream caps, or both; at least one output cap is mandatory.
4. Start each child in a new process session and terminate its complete process group on success, timeout, output overflow or other exceptional exit. After `SIGTERM`, wait up to one second for the process group itself to disappear; send `SIGKILL` only if the group remains. Waiting for the original leader alone is not evidence that descendants have exited.
5. Return the native exit status and captured output without interpreting domain semantics.
6. Keep executable selection, workspace/path validation, environment allowlists, timeout budgets, output limits and domain-specific errors in each adapter.
7. Do not expose the shared runner as an MCP tool or general-purpose shell interface.

## Consequences

- Codebase Memory and future OpenSpec adapters can share one tested implementation of process supervision.
- Adapters retain independent security policies and operation allowlists.
- The change adds no runtime dependency, daemon, container or network hop.
- Future native adapters can reuse the same primitive without copying process lifecycle code.
