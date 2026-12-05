# Codebase Memory through MCP Lab Core

Codebase Memory remains the native code graph/index engine. MCP Lab owns the workspace registry, component installation identity, exact-revision freshness receipt and the agent-facing access gate. The Core does not reimplement a graph database or silently rebuild an index.

## Prepare a workspace

Register the workspace explicitly, install the pinned Developer profile, and index it through MCP Lab:

~~~sh
mcp-lab workspace add my-project /absolute/path/to/repository
mcp-lab workspace list

mcp-lab --root /path/to/mcp-lab bootstrap --profile developer
mcp-lab --root /path/to/mcp-lab codebase index <workspace-id> \
  --mode fast --coverage-path src/main.py
mcp-lab --root /path/to/mcp-lab codebase status <workspace-id> \
  --coverage-path src/main.py --require-fresh
~~~

Indexing requires a clean Git workspace. The receipt is written under MCP Lab's ignored project-local state, not into the source repository.

## MCP Core graph tools

The Core exposes two bounded, read-only tools:

| Tool | Inputs | Limits |
|---|---|---|
| `codebase_search_graph` | `workspace_id`, `query`, optional `limit` | query 1–500 characters; limit 1–50 |
| `codebase_trace_path` | `workspace_id`, `function_name`, optional `direction`, `depth`, `limit` | direction inbound/outbound/both; depth 1–5; limit 1–50 |

Both operations use the Codebase Memory `scout` tool profile. MCP Lab does not expose `index_repository`, deletion, trace ingestion or other maintenance operations through the graph proxy.

## Freshness gate

Before every graph query, MCP Lab:

1. Resolves the supplied workspace ID through its own registry and revalidates the canonical workspace path.
2. Reads and validates the MCP Lab-owned index receipt.
3. Verifies that the workspace root, project identity, Git HEAD and clean working-tree state still match the indexed snapshot.
4. Verifies the installed Codebase Memory version, pinned artifact digest and executable digest.
5. Rejects the query if any freshness check fails.

The response includes the workspace ID, Codebase Memory project ID, indexed Git SHA and receipt timestamp. A stale or missing receipt fails closed with explicit reasons. The Core never automatically reindexes during a query.

To recover, inspect the stale reason, review the workspace, run the explicit MCP Lab index command again, and confirm `codebase status --require-fresh` before retrying.

## Execution and performance

- Fixed native operations only: `search_graph` and `trace_path`.
- Explicit registered workspace; no arbitrary filesystem path in graph tool arguments.
- The upstream process runs with `CBM_ALLOWED_ROOT` restricted to that workspace and the `scout` profile.
- No shell or arbitrary command passthrough.
- The freshness check reuses the already verified binary path; it does not hash the same executable twice within one query.
- Each graph call launches a bounded one-shot native CLI operation. CI measures this path alongside MCP initialize/list and status latency.

The two exposed tools are an initial safe slice, not the entire Codebase Memory tool catalogue. Additional read-only scout tools require their own schemas, path policy and freshness/coverage tests before exposure.
