# ADR 0015: Bind Codebase Memory indexes to exact checkout evidence

- **Status:** Accepted
- **Date:** 2026-12-05
- **Related:** ADR 0012 — Codebase Memory index freshness

## Context

Codebase Memory 0.12.1 exposes the live Git context of the current checkout through `index_status`; it does not persist the Git revision that produced the published graph. A successful index command alone is therefore not durable evidence that a later graph query describes the current workspace.

## Decision

- Maintain one schema-versioned receipt per MCP Lab workspace under `default_state_dir()/codebase-memory/receipts/`, outside the Git working tree.
- Bind each receipt to the MCP Lab workspace ID, Codebase Memory project ID, canonical workspace root, canonical Git root, exact Git HEAD, clean-tree state, Codebase Memory version, index mode and successful index timestamp.
- Capture the checkout immediately before indexing. After indexing and all required verification calls succeed, capture it again. Write a receipt only if both snapshots are identical and clean. Git inspection uses fixed read-only argv, a bounded timeout/output limit, strips caller-supplied GIT_* environment overrides, disables system/global Git configuration and disables fsmonitor.
- Write through a temporary file in the same directory, set mode 0600, flush and fsync the file, atomically replace the receipt, then fsync the containing directory. State directories use exact mode 0700 and must be owned by the current user.
- Reject symlinked/special receipt files, broad permissions, oversized or malformed JSON, unknown schema versions and invalid identifiers. Do not repair or silently overwrite untrusted state.
- Before graph evidence is used, compare the receipt with the current canonical roots, Git HEAD, clean-tree state and pinned Codebase Memory version. Missing, stale, malformed or unverifiable evidence fails closed.
- The receipt contains metadata only. It does not duplicate Codebase Memory's graph, store source contents or contain credentials.
- Do not add a watcher, daemon, database server or second code graph.

## Consequences

- MCP Lab owns the freshness decision while Codebase Memory remains the sole owner of indexing and graph queries.
- A source change during indexing cannot produce a fresh receipt.
- A later source change, dirty checkout, project/root mismatch or component-version change invalidates graph evidence.
- This change establishes the receipt and validation primitives. Invoking the native indexer and enforcing the gate on every graph query remain separate integration work.
