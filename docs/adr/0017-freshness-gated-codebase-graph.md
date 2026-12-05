# ADR 0017: Gate Codebase Memory graph tools on the MCP Lab receipt

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

Codebase Memory owns the derived graph, while MCP Lab owns the workspace registry and the receipt binding that graph to a canonical root, clean Git revision and installed component identity. The CLI already refuses stale receipts, but agents could previously connect directly to the scout server and bypass the MCP Lab freshness gate.

## Decision

1. Expose only two initial graph operations through the canonical MCP Core: `search_graph` and `trace_path`.
2. Require a registered `workspace_id`; do not accept arbitrary workspace paths in graph tool arguments.
3. Before every query, verify the MCP Lab-owned receipt against the canonical workspace, current Git HEAD/clean tree and installed Codebase Memory version/artifact/binary digests.
4. Reuse the verified binary path from the same status evaluation so a query does not hash the executable twice.
5. Invoke the native Codebase Memory CLI using the restricted `scout` profile and fixed tool arguments.
6. Never auto-index or repair a stale index inside a query. Return explicit stale reasons and require a separate operator-initiated index operation.
7. Keep maintenance, deletion and trace-ingestion tools outside the Core graph proxy.

## Consequences

- Every agent-facing graph answer carries a verifiable indexed Git SHA and timestamp.
- Dirty or changed workspaces fail closed before Codebase Memory is invoked.
- The Core does not duplicate graph semantics or expose a generic upstream tool proxy.
- The first version exposes only search and trace; other read-only tools remain separate qualification work.
- One-shot CLI process startup adds bounded per-call overhead; CI measures it before any persistent child/session optimization is considered.
