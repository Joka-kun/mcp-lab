# Developer Ecosystem

**Status:** mandatory MCP Lab product scope. Upstream versions and artifact hashes are pinned. The dedicated Developer image and native end-to-end workflows are the next implementation milestone.

## Ownership

MCP Lab integrates and manages the lifecycle of four mature upstream components. It does not reimplement their domains.

- **Beads** owns tasks, dependencies, blockers, claims, readiness and task status.
- **OpenSpec** owns requirements, proposals, design, implementation plans, validation and archival.
- **Codebase Memory** owns repository parsing, symbols, graph, relationships, impact analysis and index freshness.
- **Superpowers** owns agent-side engineering skills and methodology.

MCP Lab owns installation, profile selection, authorization boundaries, diagnostics, update/rollback orchestration and acceptance evidence.

## Pinned upstream components

### Beads 1.3.4

Upstream: https://github.com/gastownhall/beads

Install the native `bd` binary in the Developer image. Use Beads' embedded Dolt storage; do not add another database or task queue. The `.beads` directory is native project state, not an MCP Lab-owned task database.

Initialize with the upstream mode that skips automatic edits to agent instruction files. MCP Lab's own `AGENTS.md` remains version-controlled and authoritative.

Do not install the 1.4.0 release candidates. The RC series documents a one-way schema-v74 migration from the 1.3 line. A stable 1.4 release must pass a copied-database upgrade/restore rehearsal before adoption.

### OpenSpec 2.3.0

Upstream: https://github.com/Fission-AI/OpenSpec

Install the standalone Linux binary in the Developer image; this release does not require Node.js. OpenSpec owns the project-local `openspec/` tree and the lifecycle of proposals, specs, tasks, validation and archives.

Use native commands such as:

- `openspec status --json`
- `openspec list --json`
- `openspec validate --all --json`
- `openspec new change`
- `openspec archive`

Use the upstream agent skills for proposal/apply/archive workflows. They are reusable agent instructions, not background jobs or enforced CI checks. MCP Lab must retain independent CI acceptance tests.

### Codebase Memory 0.12.1

Upstream: https://github.com/DeusData/codebase-memory-mcp

Install the official portable Linux binary in the Developer image. Use the native CLI and MCP server; do not build a parallel parser, graph database or source index.

Constrain it with `CBM_ALLOWED_ROOT` to the selected repository. Place index/cache state under the project-local `.state/codebase-memory/` directory. Disable the watcher and optional UI by default. Index explicitly after a clean commit, then use native `index_status` and `check_index_coverage` results to verify exact Git-revision freshness.

Codebase Memory may be connected directly as a separate MCP server by clients that support multiple server entries. MCP Lab Core does not proxy or reimplement its native MCP tools.

### Superpowers 7.0.2

Upstream: https://github.com/obra/superpowers

Pin the exact upstream tag object and commit in the component lock. Superpowers is an agent-side plugin/skills framework, not a daemon or native runtime binary.

Install it through the supported agent's native marketplace or documented installer. Examples include the Codex plugin marketplace, Claude Code's official plugin marketplace and Cursor's plugin marketplace. Do not copy or fork the upstream skill set merely to create an MCP Lab-specific variant.

MCP Lab records the pinned version and provides native installation/update instructions. It must not claim that Superpowers is installed merely because the source repository is pinned. Agent-side discovery and use require separate acceptance evidence.

## Packaging decision

The three native binaries are installed into a **dedicated Developer OCI image**, separate from the Core image.

- Core image remains small and contains no Beads, OpenSpec or Codebase Memory binaries.
- The Developer image extends the exact Core runtime and installs only the pinned native artifacts from `versions/developer-ecosystem.lock.json`.
- Build-time installation verifies archive SHA-256, exact executable member and reported version before the image is produced.
- The Developer Compose service is opt-in. It runs non-root with a read-only container filesystem, no Docker socket, no tunnel API key and no server secrets. Its write access is limited to the selected MCP Lab project workspace and its project-local state.
- The image contains the lock manifest and third-party notices so installed versions and licensing remain inspectable.
- Each upstream component is independently upgradeable and rollbackable; no opaque all-tools update is permitted.

Superpowers remains agent-native and is not copied into the Developer image. Its installation is delegated to the supported agent plugin manager.

## Engineering workflow

1. Create/claim the Beads task and verify dependencies are ready.
2. Create or update an OpenSpec change for significant behavior/architecture changes.
3. Confirm repository, branch, clean worktree and exact Git HEAD.
4. Query Codebase Memory for architecture, symbols, dependencies, impact and relevant tests.
5. Use Superpowers for design, planning, TDD, systematic debugging, review and verification.
6. Implement in a dedicated Git worktree when multiple agents are active.
7. Run focused tests, full CI, security checks and product acceptance.
8. Commit the verified implementation and record evidence.
9. Validate/archive the OpenSpec change.
10. Complete the Beads task only after evidence exists.
11. Re-index the new clean commit and verify coverage and revision freshness.

## Concurrency

Use native Beads atomic claims and separate Git worktrees for parallel agents. Each agent must modify an isolated worktree. Codebase Memory indexes a specific selected worktree/revision; stale indexes must not be presented as current.

Do not add a queue, message broker, agent scheduler or custom orchestration framework without a demonstrated race or workload requirement.

## MCP Lab Developer profile responsibilities

- Install the pinned native binaries into the isolated Developer image.
- Verify versions and binary integrity without initializing project state.
- Provide bounded, typed adapters for Beads and OpenSpec commands.
- Expose Codebase Memory through its native MCP server or direct client configuration.
- Provide exact native plugin installation/discovery instructions for Superpowers.
- Report readiness per component; missing one component must not be hidden by an aggregate green status.
- Keep indexes, Beads state and OpenSpec data within the selected project workspace.
- Provide independent update, backup/recovery and rollback procedures.

## Acceptance gates

A successful download or version command is not end-to-end qualification. A Developer profile release requires:

- Beads: task create, dependency, ready, claim and close.
- OpenSpec: change creation, spec validation and archive.
- Codebase Memory: index, graph query, coverage and exact Git-revision freshness.
- Superpowers: skill discovery and supported agent use in each supported harness.
- Clean install, update, backup/restore and rollback for every component.
- Proof that the Core image remains free of Developer binaries and dependencies.
