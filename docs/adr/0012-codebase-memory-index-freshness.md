# ADR 0012: Track Codebase Memory index freshness in MCP Lab

- Status: Accepted
- Date: 2026-12-05

## Context

MCP Lab pins Codebase Memory 0.12.1. Its verbose `index_status` response includes the project's canonical root and a Git context resolved from the current filesystem, including the current `head_sha`. It does not expose a persisted Git SHA identifying the revision from which the published graph was built.

A successful synchronous `index_repository` call bracketed by a clean checkout and matching Git HEAD checks is sufficient to prove the CI smoke test indexed that exact checkout. It is not sufficient for long-lived production use: the branch can move or files can change after indexing while the live Git context changes independently of the graph snapshot.

`check_index_coverage` provides useful per-path freshness metadata, but it is not a durable whole-project index receipt.

## Decision

1. MCP Lab MUST maintain a small, versioned index receipt for every managed Codebase Memory project.
2. The receipt MUST bind the canonical project root, Codebase Memory project identifier, exact Git HEAD at successful index time, clean/dirty working-tree state (or a deterministic tracked/untracked tree digest), Codebase Memory version/artifact identity, index mode and successful index timestamp.
3. The receipt MUST be written atomically only after the synchronous index and required verification calls succeed. A failed reindex MUST NOT replace the last known-good receipt.
4. Before graph-based evidence is used, MCP Lab MUST compare the current canonical root, Git HEAD and working-tree state with the receipt and verify coverage for cited paths.
5. If the receipt is absent, malformed, stale, or cannot be checked, MCP Lab MUST mark the graph evidence stale/unverified and MUST NOT present it as current. It must request or schedule an explicit reindex through the managed lifecycle.
6. Do not treat `index_status.git.head_sha` as the indexed snapshot SHA. It is live Git context in the pinned v0.12.1 release.
7. Keep the receipt outside Git, use owner-only filesystem permissions, version its schema and keep it separate from Codebase Memory's graph database.

## Implementation performance

The Git snapshot resolves the repository root and HEAD in one `git rev-parse` process, then reads porcelain-v1 status in a second process. It uses `--untracked-files=normal`, which reports an untracked directory once instead of enumerating every file beneath it; any such entry is sufficient to reject a dirty workspace. The empty clean-tree status and its digest remain unchanged for existing receipts. Together, these changes reduce snapshot process launches from three to two and avoid unnecessary per-file untracked enumeration.

## Consequences

- No second database, watcher service or graph implementation is introduced; the receipt is small lifecycle metadata.
- MCP Lab owns the freshness decision while Codebase Memory remains the sole owner of graph indexing and queries.
- Graph-based answers fail closed when source freshness cannot be established.
- A future upstream release may expose a persisted index revision; MCP Lab can consume that evidence after version-specific verification, while retaining the receipt as a compatibility boundary.
