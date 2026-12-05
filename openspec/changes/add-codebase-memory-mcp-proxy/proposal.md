# Proposal: Freshness-gated Codebase Memory graph tools

## Why

MCP Lab owns an exact-revision Codebase Memory receipt and the CLI refuses stale graph evidence, but the canonical MCP Core does not yet mediate agent-facing graph calls. An agent could connect directly to the scout server and bypass the receipt gate.

## What Changes

- Expose native `search_graph` and `trace_path` through the canonical MCP Core.
- Resolve workspaces only through MCP Lab's registry.
- Verify the MCP Lab receipt, current Git snapshot and installed binary identity before every graph query.
- Use only the upstream read-only scout profile and fixed tool arguments.
- Fail closed on missing/stale receipts; never auto-index.
- Extend CI to verify fresh graph search/trace and rejection after a controlled untracked source change.

## Capabilities

### New Capabilities

- freshness-gated-codebase-graph: agent-facing Codebase Memory graph search and trace guarded by an MCP Lab-owned exact-revision receipt.

### Modified Capabilities

- native-developer-ecosystem: define Core graph proxy and stale-index rejection behavior.

## Impact

- Adds two MCP tools and bounded Codebase Memory query functions.
- Adds no new runtime dependency and does not change Codebase Memory's graph format or ownership.
