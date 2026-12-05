# Design: Freshness-gated Codebase Memory graph tools

## Context

MCP Lab already records the canonical workspace root, indexed Git SHA, clean-tree state, installed Codebase Memory version/artifact/binary identity, index mode/time and verified coverage paths. The current CLI checks this receipt, but the MCP Core has no graph proxy.

## Goals

- Make the MCP Lab receipt the mandatory gate for every exposed graph query.
- Keep Codebase Memory as the native graph authority.
- Expose only a small, read-only scout surface.
- Reject stale evidence before starting the upstream process.
- Avoid duplicate binary hashing in one query path.

## Non-goals

- Reimplementing the Codebase Memory graph/index.
- Exposing arbitrary upstream tool names or arguments.
- Automatic reindex, watcher or background maintenance.
- Exposing write, delete, trace-ingestion or other maintenance operations.
- Exposing every scout tool in the first version.

## Technical approach

- Refactor index status into one internal context evaluation that returns the public status, canonical workspace, product root and already verified binary path.
- Keep the public CLI status response unchanged.
- Add fixed `search_graph` and `trace_path` functions. Validate query/name lengths and numeric bounds before execution.
- Invoke Codebase Memory with `--tool-profile=scout` and fixed JSON arguments.
- Wrap results with workspace ID, project ID, indexed Git SHA and receipt timestamp.
- Add two MCP Core tools that import the Codebase Memory adapter lazily.
- Extend CI's existing Codebase Memory smoke test to call the real Core over STDIO, verify graph search/trace, then create an untracked probe and assert that the next graph query fails with `working_tree_dirty`. Remove the probe in a `finally` block.

## Security and failure behavior

Unknown workspace IDs, missing receipts, dirty worktrees, Git SHA mismatch, binary identity mismatch, invalid query parameters and upstream errors fail closed. No shell is invoked, no automatic reindex occurs, and no maintenance profile is exposed.

## Performance

The receipt/status context computes the installed binary identity once per call and passes the verified path to the native query. The query remains a one-shot subprocess under the existing bounded Codebase Memory runner. CI records end-to-end MCP latency; a persistent process is deferred until measurements justify the added lifecycle complexity.
