# Change: Core-level Codebase Memory graph proxy

## Why

Codebase Memory owns the graph, but MCP Lab owns workspace identity, freshness receipts and the decision about whether graph evidence may be shown to an agent. Exposing the upstream scout server directly would bypass that decision. Repeating one coverage subprocess per result path also adds avoidable latency.

## What changes

- Add four narrow MCP Core tools: graph search, symbol trace, code snippet and exact-file outline.
- Resolve every request through an explicitly registered MCP Lab workspace ID.
- Use only Codebase Memory's read-only `scout` tool profile for agent-facing calls.
- Verify receipt, canonical workspace, exact Git HEAD, clean working tree and installed Codebase Memory binary before each graph query.
- For search, trace and snippet, extract every returned source path and verify it is present in the receipt and has fresh, complete upstream coverage before returning any graph evidence.
- For file outline, verify the exact requested file path before the native read.
- Batch coverage verification for up to 128 paths in one bounded upstream call.
- Fail closed on malformed output, missing source paths, stale coverage, incomplete metadata or unregistered workspaces.

## Non-goals

- Do not replace or duplicate the upstream graph database.
- Do not expose index, rebuild, project-delete or other maintenance tools through MCP Core.
- Do not add a background watcher, daemon or second persistence layer.
