# Developer Ecosystem

**Status:** mandatory product profile; upstream pins researched, integration not yet qualified  
**Date:** 2026-12-04

The Developer profile is first-class. It must not create replacements for upstream task, specification, code-intelligence or skill systems.

## Pinned upstream components

| Component | Selected version | Native interface | Data owner |
|---|---:|---|---|
| [Beads](https://github.com/gastownhall/beads) | 1.3.4 stable | `bd` CLI and native agent integrations | Dolt-backed Beads store |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec) | 2.3.0 | Standalone `openspec` CLI and agent skills | Versioned OpenSpec Markdown |
| [Codebase Memory](https://github.com/DeusData/codebase-memory-mcp) | 0.12.1 | Native binary, CLI and MCP tools | Codebase Memory graph/index |
| [Superpowers](https://github.com/obra/superpowers) | 7.0.2 | Agent-native plugins and skills | Upstream skill pack and agent installation |

All four upstream repositories declare MIT licensing. Exact release asset SHA-256 values and the Superpowers commit pin are in [stack.lock.json](../versions/stack.lock.json).

## Beads

Beads is the only task/dependency engine.

- Use native `bd` CLI, readiness, dependencies and atomic claims.
- Embedded Dolt is the single-writer default. Test concurrent writes before enabling server mode.
- Server mode is the multi-writer option; adopt only when measured multi-agent use requires it.
- Do not edit Dolt files or mirror tasks in MCP Lab.
- Do not commit the embedded/server Dolt data directory as ordinary source. Use native backup/sync for cross-machine sharing.
- The upstream `beads-mcp` adapter exists. MCP Lab's Core is already the canonical MCP server, so the initial design uses a narrow adapter over `bd` rather than another MCP gateway.
- Pin stable 1.3.4; hold the 1.4 release candidate and its schema migration until a stable release and rollback are qualified.

## OpenSpec

OpenSpec owns requirements, specs, proposals, plans, validation and archive.

- Initialize and operate it through the native CLI.
- Significant architectural/functional changes must have traceable OpenSpec artifacts.
- CI runs `openspec validate --all --strict`; agent lifecycle actions are not CI enforcement.
- v2.3.0 lifecycle actions are agent instructions, not background jobs.
- Keep specifications and change archives in Git; no second spec database.
- Prefer the standalone binary to avoid a Node runtime dependency.

## Codebase Memory

Codebase Memory owns the structural code index and graph.

- Use the native indexer, CLI and query operations; do not write another parser or graph database.
- Restrict indexing with `CBM_ALLOWED_ROOT`.
- Use `index_repository`, `index_status`, `check_index_coverage` and native symbol/source/impact queries.
- Index MCP Lab itself at the exact Git revision being analyzed.
- A current `index_status` response is not enough to prove the graph's indexed revision.

For each index: resolve a commit, create a clean detached worktree, run native indexing, confirm SHA and cleanliness remain unchanged, check status/coverage, run representative known-symbol queries and persist a receipt with repo, worktree, commit, CBM version, index result and query evidence. Refuse graph-backed answers when the current source does not match the receipt. The receipt is provenance metadata, not another index.

## Superpowers

Superpowers is an agent-side methodology layer, not a daemon.

- Pin v7.0.2 to commit `22f0b463e7a5e579904dd6211a520321035526f7`.
- Install original skills separately for each supported agent through its native marketplace/plugin mechanism.
- Codex App/CLI and Claude Code have upstream marketplace paths; Cursor, OpenCode and other harnesses have their own instructions.
- Discover skills from the installed upstream pack. Do not fork or rewrite skills.
- Preserve user-authored settings and skills during install/update/rollback.

MCP Lab development follows Superpowers brainstorming, planning, TDD, systematic debugging, worktree, review and verification workflows.

## Unified workflow

```text
Beads task/dependencies
        ↓
OpenSpec requirements/design/acceptance
        ↓
Codebase Memory investigation at exact Git revision
        ↓
Superpowers planning, TDD, implementation and review
        ↓
Git commit and reproducible CI
        ↓
Codebase Memory re-index + revision receipt
        ↓
OpenSpec validation and archive
        ↓
Beads completion with evidence
```

Traceability: `Requirement → OpenSpec change → Beads task → source changes → tests → commit → CI result → index receipt → archived change → completed task`.

The Core completion adapter will require a verified evidence receipt before closing a task. CI independently checks the evidence contract so direct CLI use cannot silently bypass the merge gate.

## Install and lifecycle contract

The future `mcp-lab developer` command group provides:

- `install`: install four pinned components and initialize the repo using native commands.
- `status` / `doctor`: versions, integrity, configuration, Beads health, OpenSpec validation, index freshness and agent skill discovery.
- `update <component>`: update one component independently after compatibility checks.
- `backup` / `restore`: native Beads backup, versioned OpenSpec/Git, Codebase Memory native backup/rebuild.
- `rollback <component>`: restore previous pin and compatible state.
- `skills list/install/status`: use native agent marketplace paths and preserve user config.

Superpowers is installed into the agent environment, not run as a server.

## Qualification gates

- [ ] Beads task creation, dependency, ready, atomic claim, close and doctor workflows.
- [ ] MCP Lab persistent Beads store and dependency-linked roadmap tasks.
- [ ] OpenSpec init, proposal/spec/task, strict validation and archive.
- [ ] Codebase Memory indexes MCP Lab at a fixed commit and returns verified symbols.
- [ ] Revision freshness receipt and stale-query rejection.
- [ ] Superpowers discovery/installation for supported agent harnesses.
- [ ] Independent component update, backup, restore and rollback.
- [ ] Multi-agent worktree and Beads concurrency tests.
