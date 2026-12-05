# ADR 0011: Expose Codebase Memory through a freshness-gated Scout proxy

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

Codebase Memory 0.12.1 is the native owner of the source graph and MCP query implementation. Its default tool profile includes maintenance operations such as index_repository, project deletion and ADR management. Its analysis profile also includes trace ingestion. Directly exposing either profile to an agent grants more authority than required.

MCP Lab also owns the exact-revision receipt because upstream index_status reports live Git context, not the persisted revision that produced the graph. A separate CLI freshness check is insufficient if agents can query the upstream Scout server directly through another route.

## Decision

1. MCP Lab Core is the supported agent-facing Codebase Memory endpoint. It exposes codebase_index_status, codebase_search and codebase_trace; graph operations accept only an MCP Lab registered workspace ID.
2. Before every graph query, Core verifies the registered canonical root, exact Git HEAD, clean working tree, installed Codebase Memory version/artifact/binary identity and every coverage path recorded in the receipt.
3. If any freshness check is missing, malformed, stale or unavailable, Core rejects the request before starting the upstream Codebase Memory process.
4. Core starts the upstream server with --tool-profile=scout and forwards only the fixed search_graph and trace_path operations. No arbitrary tool-name or argument passthrough is allowed.
5. The all and analysis profiles MUST NOT be exposed through the agent-facing MCP channel. Index creation and maintenance remain explicit, bounded CLI operations outside the agent-facing tool surface.
6. Each request uses a short-lived upstream Scout stdio session with fixed executable, explicit workspace cwd, a restricted environment, a deadline and the selected registered workspace root in CBM_ALLOWED_ROOT. A persistent process pool is deferred until measurements justify its lifecycle complexity.
7. Cache and runtime state MUST live outside Git. Disable watcher, auto_watch and auto_index by default; indexing is explicit.

## Consequences

- Agents receive a single MCP Lab tool surface and cannot bypass the receipt gate through the supported Codebase Memory route.
- The upstream Codebase Memory graph remains the sole graph authority; MCP Lab does not duplicate its database or parser.
- Only search and trace are proxied initially. Code snippets, file outline, architecture, project listing and coverage remain future read-only adapter work.
- The short-lived process model favors isolation and simple cleanup; its startup cost must be measured before introducing connection pooling.
