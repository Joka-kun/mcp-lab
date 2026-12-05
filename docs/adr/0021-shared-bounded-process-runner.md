# ADR 0021: Share bounded native process supervision

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

The implementation currently relies on POSIX process groups and selector support for pipes. Linux and macOS are the supported targets for this helper; Windows Job Object-based process-tree supervision is not implemented and must not be claimed as supported.

The Codebase Memory and OpenSpec adapters each implemented their own selector-based subprocess runner, deadline handling, output buffering and process-group cleanup. The duplicated mechanisms can drift in timeout, cancellation and descendant cleanup behavior even though both adapters require the same low-level guarantees.

## Decision

1. Move only OS-level process supervision into the shared MCP Lab process module.
2. Keep each adapter responsible for its fixed executable/operation allowlist, explicit working directory, environment allowlist, timeout and output budget.
3. Drain stdout and stderr concurrently with nonblocking pipes and a monotonic deadline.
4. Enforce per-stream output limits and an optional aggregate limit. Codebase Memory retains its existing 2 MiB per-stream limit; OpenSpec retains its 1 MB aggregate limit.
5. Start each child in a new process group and terminate surviving descendants on timeout, output overflow or adapter exit.
6. Return the native exit status and captured streams; each adapter retains its own domain-specific error and exit-code semantics.
7. Never invoke a shell or accept arbitrary command strings.

## Consequences

- One implementation owns process lifecycle, output bounds and descendant cleanup.
- Codebase Memory and OpenSpec retain independent policies and upstream semantics.
- The change adds no runtime dependency, service or background process.
- Selector polling is removed; the runner waits for readiness or the actual deadline rather than waking periodically.
- Non-POSIX platforms fail before spawning a child; Windows Job Object support remains a separate implementation requirement.
- Future native adapters may reuse this helper only when they satisfy the same explicit argv/cwd/environment contract.

## Verification

- Shared unit tests cover concurrent stream capture, per-stream and aggregate output limits, invalid command strings, deadlines and descendant cleanup.
- Existing adapter tests continue to verify Codebase Memory and OpenSpec error/return-code behavior.
- CI strictly validates this OpenSpec change and runs the full adapter test suite.

## Architecture fitness function

A repository-wide scan of the current runtime modules found no other subprocess, selector or process-group implementation. CI now enforces this single-owner boundary through an AST-based architecture test: only mcp_lab.process may import or invoke native process-supervision APIs.
