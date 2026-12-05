# ADR 0012: Track and enforce Codebase Memory index freshness

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

MCP Lab pins Codebase Memory 0.12.1. Its verbose index_status response includes the project's canonical root and Git context resolved from the current filesystem, including the current head_sha. It does not expose a persisted Git SHA identifying the revision from which the published graph was built.

A successful synchronous index_repository call bracketed by a clean checkout and matching Git HEAD checks proves that the CI smoke test indexed that exact checkout. It is not sufficient for long-lived use: the branch can move or files can change after indexing while live Git context changes independently of the graph snapshot.

check_index_coverage provides useful per-path freshness metadata, but it is not a durable whole-project index receipt.

## Decision

1. MCP Lab MUST maintain a small, versioned index receipt for every managed Codebase Memory project.
2. The receipt MUST bind the canonical project root, Codebase Memory project identifier, exact Git HEAD at successful index time, clean/dirty working-tree state, Codebase Memory version/artifact/binary identity, index mode and successful index timestamp.
3. The receipt MUST include the requested metadata_match coverage paths and MUST be written atomically only after synchronous indexing and required verification calls succeed. A failed reindex MUST NOT replace the last known-good receipt.
4. Before every agent-facing graph call, MCP Lab Core MUST compare the current registered canonical root, Git HEAD, working-tree state and installed binary identity with the receipt, then verify every recorded coverage path. A caller may not supply an arbitrary project ID or filesystem path.
5. If the receipt is absent, malformed, stale, or cannot be checked, Core MUST reject the graph request before starting the upstream process. It MUST NOT present stale graph output as current.
6. The codebase_index_status tool reports the receipt/freshness decision. Successful search/trace responses include the workspace ID, indexed Git SHA and verified coverage paths.
7. Do not treat index_status.git.head_sha as the indexed snapshot SHA. It is live Git context in the pinned v0.12.1 release.
8. Keep the receipt outside Git, use owner-only filesystem permissions, version its schema and keep it separate from Codebase Memory's graph database.
9. When a caller supplies no narrower coverage filter, validate the complete coverage set recorded in the receipt before returning graph evidence.

## Implementation performance

The Git snapshot resolves repository root and HEAD in one git rev-parse process, then reads porcelain-v1 status in a second process. It uses --untracked-files=normal, which reports an untracked directory once instead of enumerating every file beneath it; any such entry is sufficient to reject a dirty workspace. Together, these changes reduce snapshot process launches from three to two.

## Consequences

- No second database, watcher service or graph implementation is introduced; the receipt is small lifecycle metadata.
- MCP Lab owns the freshness decision while Codebase Memory remains the sole owner of graph indexing and queries.
- Graph-based answers fail closed when source freshness cannot be established.
- The Core proxy and CLI share one status evaluation, so a graph call does not hash the installed binary twice within a single request.
