# ADR 0017: Mediate Codebase Memory graph access through MCP Core

- **Status:** Accepted
- **Date:** 2026-12-05
- **Related:** ADR 0012 — Codebase Memory freshness; ADR 0016 — receipt hardening

## Context

The upstream Codebase Memory graph is derived state. MCP Lab owns the registered workspace, exact-revision receipt and policy for whether graph evidence is current. Direct agent access to the upstream scout server would bypass that policy. Verifying one result path with one subprocess also makes multi-file queries unnecessarily expensive.

## Decision

- MCP Core is the sole agent-facing Codebase Memory gateway. Expose only narrow search, trace, snippet and exact-file-outline tools that require a registered MCP Lab workspace ID.
- Before a graph query, verify the receipt, canonical workspace root, Git root/HEAD, clean tree, pinned component version, artifact digest and installed binary digest.
- Use fixed upstream tool names and JSON arguments. Route read-only graph and coverage calls through `--tool-profile=scout`; route `index_repository` through the maintenance profile only from explicit local CLI workflows. Never expose maintenance operations to agents.
- For search, trace and snippet, extract every source path from the structured result. A non-empty response with no verifiable source path fails closed.
- Require each result path to exist in the receipt's verified coverage and pass a fresh upstream `check_index_coverage` call. Require `generation_matches=true`, `hash_records_complete=true`, `path_returned` equal to the requested count, and each path to report `status=no_recorded_issue` plus `freshness=metadata_match`.
- Verify multiple result paths in one request, capped at 128 paths, rather than starting one subprocess per path.
- For exact-file outline, validate and verify the requested relative path before the native read.
- Return the exact workspace ID, Codebase Memory project ID, Git SHA and verified paths alongside the graph result.
- Do not return partial graph output when any result path is stale or unverified. Empty results may be returned only when the upstream response explicitly indicates zero rows/results.

## Consequences

- Codebase Memory remains the only graph/index owner; MCP Lab owns freshness policy and the agent-facing boundary.
- Stale or partial graph evidence cannot be silently presented as current.
- Multi-file coverage checks use one bounded subprocess, reducing per-result process overhead.
- The agent-facing tool surface is deliberately read-only; indexing and maintenance remain explicit local CLI operations.
