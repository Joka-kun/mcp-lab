# Developer Ecosystem

**Status:** mandatory product scope; upstream versions selected and pinned; product installation and end-to-end qualification remain pending.

## Ownership contract

- Beads — what work exists, its dependencies, blockers, owner and status.
- OpenSpec — what should change, why, requirements, design and acceptance.
- Codebase Memory — how the actual repository is structured and what a change affects.
- Superpowers — how the agent performs engineering work.
- Git — authoritative source history.
- GitHub and CI — collaboration, review and independent verification.
- MCP Lab — installation, configuration, authorization, lifecycle, diagnostics, compatibility and evidence integration.

MCP Lab must not create parallel task records, specifications, code graphs or engineering methodology.

## Pinned upstream components

All four projects are MIT-licensed. Exact Linux amd64/arm64 artifact hashes or source commit pins are recorded in versions/developer-ecosystem.lock.json.

### Beads 1.3.4

Upstream: https://github.com/gastownhall/beads

Use the native bd CLI and embedded Dolt storage. Beads owns the task/dependency graph, readiness, blockers, claims, task status and agent continuity. Its JSON output is the adapter contract.

Initial project setup must preserve MCP Lab's own AGENTS.md: use the native initialization mode that skips automatic agent-file changes, then keep the project guidance under version control. The .beads directory is native Beads state, not a custom MCP Lab task database.

Do not install the 1.4.0 release candidates. The current RC series documents a one-way schema-v74 migration from the 1.3 line. A stable 1.4 release must pass a copied-database upgrade/restore rehearsal before it is considered.

Useful native operations include bd prime, bd ready, bd show, bd create, bd update --claim, bd dep add, bd close, bd export and bd doctor. MCP Lab adapters must use fixed argv and structured output, never shell command strings.

### OpenSpec 2.3.0

Upstream: https://github.com/Fission-AI/OpenSpec

Use the standalone release binary; it does not require Node.js. OpenSpec owns the project-local openspec directory, requirements, change proposals, technical design, implementation plans, validation and archival.

Use native commands such as openspec status --json, openspec list --json, openspec validate --all --json, openspec new change and openspec archive. Use the supported agent skills for proposal/apply/archive workflows.

OpenSpec 2.3.0 lifecycle actions are reusable agent instructions that run with the agent's existing tools. They are not background jobs or enforced CI checks. MCP Lab must retain independent CI acceptance tests.

Project-local skills are refreshed using openspec update. The product should use the supported agents selection rather than generating duplicate custom commands.

### Codebase Memory 0.12.1

Upstream: https://github.com/DeusData/codebase-memory-mcp

Use the native C executable and native CLI/MCP tools. The upstream release exposes indexing, index status, coverage checks, graph/code search, snippets, outlines, tracing, change detection and graph comparison. It owns parsing and graph storage.

Constrain it with CBM_ALLOWED_ROOT to the selected repository and place cache/index state under the project-local .state directory. Disable watcher_enabled and UI by default. Trigger indexing explicitly after a clean commit. Use native index_status and check_index_coverage results; do not recreate their graph or parser.

Index freshness is tied to a clean Git revision. Record HEAD before indexing, require a clean worktree, and re-check HEAD and worktree state after indexing. If either changes, report stale and repeat. Do not report a successful index based on binary presence alone.

The native CLI may use its own session-coordination daemon. MCP Lab must manage that according to upstream lifecycle semantics and must not introduce a second long-running indexing service.

### Superpowers 7.0.2

Upstream: https://github.com/obra/superpowers

Pin exact commit 22f0b463e7a5e579904dd6211a520321035526f7 for tag v7.0.2. The tag is unsigned; pinning the commit avoids floating-tag drift. The upstream LICENSE and Codex plugin manifest identify MIT licensing and version 7.0.2.

Superpowers is an agent-side plugin/skills framework, not a daemon. Install it through the supported agent's native marketplace or documented installer. Examples include the Codex plugin marketplace, Claude Code's official plugin marketplace and Cursor's plugin marketplace. Do not copy or fork the upstream skill set merely to create an MCP Lab-specific variant.

MCP Lab must document supported agents, verify that the skills are discoverable, and expose the exact native installation/update instructions. It must not claim that a plugin is installed just because the upstream repository is pinned.

## Integrated development lifecycle

1. Create/claim the Beads task and verify its dependencies are ready.
2. Create or update an OpenSpec change for significant behavior/architecture changes.
3. Confirm the repository identity and clean Git revision.
4. Query Codebase Memory for architecture, symbols, dependencies, impact and relevant tests.
5. Use Superpowers for brainstorming/design, planning, TDD, systematic debugging, review and verification.
6. Implement in a dedicated Git branch/worktree.
7. Run tests, static checks, security scans and relevant integration tests.
8. Record commit and actual verification evidence.
9. Validate and archive the OpenSpec change.
10. Complete the Beads task only after the required evidence exists.
11. Re-index the new clean commit and verify coverage and revision freshness.

The supported MCP Lab completion path must refuse task completion if its acceptance evidence is missing. This is a workflow guard, not a claim that arbitrary direct CLI use outside MCP Lab can be technically prevented.

## Concurrency

Use native Beads atomic claims and separate Git worktrees for parallel agents. Keep each agent's source modifications isolated. Codebase Memory indexes a specific selected worktree/revision; stale indexes must not be presented as current. Do not add a queue, message broker, agent scheduler or custom orchestration framework without a demonstrated race or workload requirement.

## Component lifecycle

The Developer profile owns:

- Exact release/commit pins and SHA-256 verification.
- Installation into a dedicated developer image or project-local tool directory.
- Per-component version and compatibility status.
- Native diagnostics and health checks.
- Independent updates and rollback.
- Project initialization and agent skill discovery.
- Index and Beads backup/recovery guidance.
- CI qualification of native workflows.

Do not update Beads, OpenSpec, Codebase Memory and Superpowers as one opaque bundle. Each upstream component must be independently upgradeable and rollbackable.

## Verification gates

A Developer profile release requires real workflows, not presence checks:

- Beads task create, dependency, ready, claim and close.
- OpenSpec change creation, spec validation and archive.
- Codebase Memory index, graph query, coverage and exact Git-revision freshness.
- Superpowers skill discovery and supported agent use.
- One end-to-end MCP Lab change using all four components.
- Negative tests for stale indexes, blocked tasks, missing specs and absent verification evidence.
