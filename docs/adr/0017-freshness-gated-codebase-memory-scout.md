# ADR 0017: Gate agent-facing Codebase Memory graph calls on freshness

- **Status:** Accepted
- **Date:** 2026-12-05
- **Related:** ADR 0012 — Codebase Memory index freshness; ADR 0014 — local workspace registry; ADR 0016 — receipt security boundaries

## Context

The managed CLI already records an exact-revision receipt and rejects stale Codebase Memory evidence. That check is insufficient if an agent can call the upstream graph MCP server directly: a stale graph could bypass MCP Lab's workspace registry and freshness decision.

Codebase Memory 0.12.1 provides a read-only `scout` tool profile with graph search and path tracing. Its maintenance and trace-ingestion profiles must not be exposed as the default agent surface.

## Decision

1. The canonical MCP Lab server exposes `codebase_status`, `codebase_search_graph` and `codebase_trace_path`.
2. Every graph request MUST include an MCP Lab registered workspace ID and one or more repository-relative coverage paths. Arbitrary filesystem paths are not accepted as workspace selectors.
3. Before a graph call, MCP Lab MUST verify the receipt, registered canonical root, current clean Git revision, installed Codebase Memory artifact/binary identity and requested upstream coverage. Missing, malformed or stale evidence MUST fail closed before the upstream MCP process starts.
4. The verified runtime context is reused within the request so binary identity is not hashed twice. The pinned upstream binary is launched with fixed argv, an explicit environment, the registered workspace as cwd and `--tool-profile=scout`.
5. Only fixed `search_graph` and `trace_path` operations are invoked through MCP Lab's existing bounded `_cbm` CLI adapter with the `scout` profile. The adapter uses fixed JSON arguments, an explicit environment, the registered workspace as cwd, a timeout and bounded output; it never invokes a shell or starts a nested MCP client. The server MUST NOT expose indexing, deletion, ingestion or other maintenance operations through the agent-facing proxy.
6. Query lengths, result limits, trace depth, direction and coverage-path count are bounded. The proxy uses a request timeout and never invokes a shell.
7. Responses include the Git revision, index timestamp and exact coverage paths that were verified for the request. Local absolute filesystem paths are not returned by the status tool.
8. Codebase Memory remains the sole owner of its graph database. MCP Lab owns the freshness receipt and access boundary; it does not duplicate the graph.

## Consequences

- Agents use one canonical MCP endpoint and cannot bypass workspace registration or freshness checks through the MCP Lab tool surface.
- Indexing and other maintenance actions remain explicit managed CLI operations.
- The first implementation starts a short-lived upstream scout CLI process per graph request using the existing bounded runner. A persistent client/session is intentionally avoided until repeatable latency measurements justify the added lifecycle complexity.
- Freshness is proven for the caller-declared coverage paths and the receipt's exact clean Git revision; callers must include the relevant source paths in each graph request.
