# ADR 0018: Core-level Codebase Memory Scout gateway

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

MCP Lab owns an exact-revision Codebase Memory receipt and a CLI freshness check. That is not sufficient if agents can call the upstream Codebase Memory MCP server directly: a direct connection can bypass the receipt and coverage gate and expose maintenance operations.

The canonical MCP Core must therefore be the only agent-facing graph access path. It must preserve Codebase Memory as the graph authority while keeping MCP Lab responsible for workspace identity, freshness and access policy.

## Decision

1. Expose only two bounded read-only Core tools: `codebase_search` and `codebase_trace`.
2. Resolve every request through an explicitly registered workspace ID. Do not accept arbitrary filesystem paths from an agent.
3. Before each graph operation, verify the MCP Lab receipt against the registered canonical workspace root, project identity, exact Git HEAD, clean working tree/status digest, installed Codebase Memory version, artifact SHA-256, binary SHA-256 and requested `metadata_match` coverage. Verify all requested paths in one bounded `check_index_coverage` call (maximum 128 paths), requiring matching generation, complete hash records, `path_total` and `path_returned` equal to the requested count, `path_has_more == false`, and exactly one row whose `requested_path` and `path` both match each requested path. Every row must report `no_recorded_issue` and `metadata_match`. Duplicate, malformed, missing, unrequested, mismatched or paginated path rows fail closed. Recheck the resolved root with a no-follow `lstat` type check immediately before state/receipt access so a post-resolution symlink replacement fails closed without another full path resolution.
4. Use the upstream `scout` tool profile for `index_status`, `check_index_coverage`, `search_graph` and `trace_path`. Keep `index_repository` in the explicit operator/CLI lifecycle only; never expose it as an MCP tool.
5. Run `codebase_search` with bounded arguments, then post-filter its structured rows by the exact file-path column against the validated receipt-covered path set. Fail closed if the upstream result has no supported row/file schema or boolean pagination metadata. Preserve the upstream continuation signal after filtering: when unfiltered pages remain, report the verified subset as incomplete and never claim an exact filtered total. Bound query length, result count and coverage-path count.
6. Mark `codebase_trace` results as navigation-only. Resolve any source file used as evidence through `codebase_search` with explicit verified coverage.
7. Fail closed on stale/missing receipts, dirty workspaces, binary mismatch, missing coverage or unknown workspace IDs. Never silently reindex or repair a workspace in response to a graph query.
8. Keep subprocess execution structured: fixed executable, fixed operation allowlist, JSON arguments, explicit workspace cwd, bounded timeout and output limits. Use the shared internal `mcp_lab._process` runner for process-group supervision; retain Codebase Memory-specific argument validation, environment policy, timeouts, output limits and domain errors. Start each native operation in its own process group and terminate the full group on timeout, output-limit failure or adapter exit, including descendants that outlive the CLI leader or retain inherited pipes.

## Consequences

- The canonical MCP server is the sole agent-facing entry point for Codebase Memory graph queries.
- Agent-facing graph access cannot bypass the MCP Lab freshness receipt or workspace registry.
- Search results are limited to verified repository-relative files; trace remains structural navigation rather than source evidence.
- Filtered search pagination is conservative: an upstream `has_more` signal remains visible, and the result is marked incomplete rather than falsely reporting that all verified matches were returned.
- The already-resolved workspace root is rechecked with `lstat` before receipt access, catching symlink replacement without repeating canonical path resolution.
- The Core resolves the registered workspace and product root once per graph request, then reuses the canonical workspace object/path for receipt freshness validation and the graph operation; the response carries the resolved workspace name, avoiding duplicate SQLite reads and path canonicalization.
- Validate each requested coverage path once and reuse the canonical list for receipt checks and graph filtering; reuse the same allowlisted subprocess environment for freshness and graph calls.
- The Codebase Memory adapter is imported only for explicit indexing or graph requests; ordinary CLI status and MCP server initialization do not load it.
- The Core verifies the installed binary once per request and reuses that verified path for the graph operation, avoiding a second full binary hash.
- Multi-file coverage checks are batched into one native process instead of spawning one subprocess per path; the request is capped at 128 exact paths.
- Indexing and other maintenance remain explicit operator workflows; no second graph database or generic shell adapter is introduced.
- Any additional Scout operation requires a reviewed schema, explicit path/coverage semantics, bounded arguments and end-to-end tests.
- A timed-out native CLI cannot leave a descendant holding MCP pipes open or continuing work after the adapter has returned.

## Verification

- Unit tests cover the Scout profile allowlist, registered-workspace resolution, exact path filtering, stale/dirty receipt rejection and navigation-only trace semantics.
- Unit tests reject duplicate, malformed, missing, unrequested, mismatched and paginated coverage rows, and require exact upstream path totals and one-to-one request/path correspondence.
- MCP in-process tests verify both tools reject unknown workspace IDs and delegate only through the guarded query adapter.
- CI uses the pinned Codebase Memory 0.12.1 binary and real MCP STDIO to exercise Core search and trace after a fresh MCP Lab-owned index receipt.
