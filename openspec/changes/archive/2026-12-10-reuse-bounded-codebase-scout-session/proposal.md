# Proposal

## Why

Every receipt-verified Codebase Memory search currently starts separate native processes for coverage validation and graph search. On a representative 257-file MCP Lab checkout, the combined calls had a p50 of about 1.55 seconds; a single Scout MCP session handled both calls in about 34 ms after a roughly 557 ms startup. Combining the calls can reduce latency while keeping the component on demand.

## What Changes

- Route each Codebase Memory graph request through one scoped Scout MCP stdio session for coverage validation and the requested graph operation.
- Preserve the existing registered-workspace, exact Git revision, installation integrity, coverage, fixed executable, environment, argument, timeout and output-bound checks.
- Close the Scout session and its child process after each request, including error, timeout and cancellation paths; do not add a permanently running service or cross-request cache.
- Keep the existing MCP Lab tool names, arguments and response shape.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `developer-ecosystem`: Codebase Memory graph operations reuse one bounded Scout MCP session for coverage and query calls, preserve fail-closed freshness and integrity checks, and leave no idle child process or temporary runtime state after the request.

## Impact

- Affects the Codebase Memory adapter, the MCP stdio client lifecycle, focused unit/integration tests, and `developer-ecosystem` qualification evidence.
- No database schema, user-facing API, component version, model configuration or background service changes.
