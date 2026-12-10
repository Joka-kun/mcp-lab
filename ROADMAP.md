# MCP Lab roadmap

Last updated: 2026-12-10

## Current state

- Default branch: `main` at `9ba815b9d19acbb8e00b1c9047176967cf03a19c13075fff2a847728981f115a`.
- Active implementation: [Draft PR #179](https://github.com/Joka-kun/mcp-lab/pull/179), branch `request/workspace-file-git-access`. Before this roadmap cleanup the PR head was `34da4804a9ef3382d636c7a48d458763ca5512414f97b56f22e2a8dd3275e76e`; the branch was 144 commits ahead of `main` and changed 59 files (+7,387 / -244). Keep it Draft; do not merge or deploy before the acceptance gates below.
- This is a documentation-only cleanup. It does not qualify or deploy the PR candidate.
- The last deployment identity recorded by earlier project evidence is `b92158b0dbcdb8031b9ca4d2ce3002d7d2a79bf6ee35b056e1e097ddaf761a91`; it is not the PR #179 candidate. Reconcile source and deployment identity before rollout.
- PR #179 implements the autonomous ChatGPT developer workflow and MCP Interface v8 (52 stable tools). Hosted ChatGPT acceptance against this candidate remains pending.
- The current Beads task state belongs to the designated native Beads database. `.beads/bootstrap.jsonl` is only the initial seed, not a live status report.

## Product and ownership contract

MCP Lab is a standalone, Docker-first developer and infrastructure control plane. It replaces the previous Home Lab product; no installed Home Lab registry, service, API, connector or daemon is a dependency or source of truth.

- **Beads 1.3.4** owns engineering tasks, dependencies, priority, status and ownership.
- **OpenSpec 2.3.0** owns requirements, change proposals, designs, tasks and lifecycle.
- **Codebase Memory 0.12.1** owns the derived code graph. MCP Lab owns the freshness receipt and access gate.
- **Superpowers 7.0.2** supplies pinned, integrity-checked skill instructions; skill content is read-only and never executed.
- **Git/GitHub** own source history and PR collaboration.
- **SQLite** stores only MCP Lab run, attempt, lease and receipt metadata.
- **MCP Lab Core/Broker/Worker** own policy, isolation, execution and audit.

Keep one canonical MCP server and one bounded adapter per upstream capability. Reuse the shared workspace resolver and process runner. Keep worker images and fixed test argv operator-owned; the model selects only an approved profile ID. Do not add a second tracker, spec engine, index engine, Git engine, scheduler, broker, snapshot store, unrestricted shell, Docker socket, root or host-network access to Core.

## PR #179 implementation scope

The branch currently contains:

- Native Beads search, idempotent task creation, CAS updates, dependency changes and verified completion receipts.
- Workspace-scoped Git status and safe HEAD/worktree file reads, with exact Git trust for the selected registered checkout.
- Isolated Beads storage: reuse a workspace's existing `.beads` store; otherwise provision a private external store under MCP Lab state through pinned Beads `BEADS_DIR` and `--stealth`. The source checkout remains read-only; backup and restore use the same store resolver.
- Content-based patch submission into a disposable checkout; the user's source worktree is not modified.
- Bounded OpenSpec creation, allowlisted artifact reads/writes, strict validation and confirmed archive.
- Fifteen pinned Superpowers skill documents with the upstream MIT license and Git blob integrity checks.
- Exact-HEAD Codebase Memory status/index operations with clean-worktree and coverage checks.
- Operator-approved Worker profiles, attempt-bound independent review, exact-tree export and publication receipts.
- One 52-tool MCP catalog with permission ceilings enforced at invocation for full, read-only and project-management connections.

## Verified evidence retained

- Beads 1.3.4 native x86-64 qualification covers dependency gating, ownership/lease contention, stale compare-and-swap rejection, Dolt backup/restore and local remote round-trips. Native ARM64 qualification remains open. See [component lock](versions/components.lock.json) and [Beads live-store verification](openspec/changes/archive/2026-12-10-enable-live-beads-store/verification.md).
- Scout dirty-tree preflight median improved from 184.17 ms to 22.60 ms by checking Git cleanliness before hashing the binary. See [Scout verification](openspec/changes/archive/2026-12-10-reuse-bounded-codebase-scout-session/verification.md).
- SQLite status counters were consolidated into one query/connection. In a 100,000-terminal-run fixture, warmed status p50/p95 improved from 13.152/15.490 ms to 7.747/9.013 ms. See [status verification](openspec/changes/archive/2026-12-10-streamline-status-state/verification.md).
- The last recorded main-branch baseline for PR #178 was 626 tests passed, 2 skipped, zero failures. This is not a test result for PR #179.
- A self-hosted isolation proof passed with network disabled, read-only root filesystem, non-root UID and no Docker socket. It is not yet linked to a Beads task or an independent review/publication receipt.
- Historical cleanup removed generated package metadata and ignored Python/pytest caches. No Git history, user data, model weights, persistent volumes or recovery points were removed.

## Active work and acceptance gates

1. **Qualify the PR branch:** run the complete unit suite, compile checks, package build, strict OpenSpec validation, native Beads/OpenSpec/Codebase smoke and self-hosted Worker profile tests against the exact PR head.
2. **Qualify the operator boundary:** configure and test the operator-owned reviewer executable and fixed Worker profiles. ChatGPT must never provide image names, shell commands or arbitrary executors.
3. **Qualify hosted ChatGPT:** deploy only a fully qualified candidate, refresh the connected tool catalog, and verify Beads task search/create, OpenSpec authoring, pinned skill reads, exact-revision Scout, isolated patch verification, independent review and completion receipts.
4. **Qualify GitHub delivery:** bind the MCP Lab workspace to `Joka-kun/mcp-lab`; in a disposable repository, prove that the exported Git tree SHA exactly matches the verified tree before creating a Draft PR. Require explicit user confirmation before every GitHub write.
5. **Resolve local-only publication:** design a separate, bounded local branch/commit flow with base-HEAD compare-and-swap, explicit confirmation, exact file/hash checks, and preservation of unrelated dirty and untracked user data. Never apply a verified patch silently to the user's worktree. Create the native Beads task through the deployed MCP catalog before implementation.
6. **Complete portability:** qualify pinned native Beads, OpenSpec and Codebase Memory artifacts on a native ARM64 host; verify clean-room Docker startup and restore/rollback.

Do not close the autonomous-agent Beads task, archive its OpenSpec change, mark the product complete, merge PR #179 or roll it out until the relevant gates have fresh evidence.

## Evidence index

- [Autonomous ChatGPT developer-agent OpenSpec change](openspec/changes/autonomous-chatgpt-developer-agent/)
- [Beads store access verification](openspec/changes/archive/2026-12-10-enable-live-beads-store/verification.md)
- [Scout verification](openspec/changes/archive/2026-12-10-reuse-bounded-codebase-scout-session/verification.md)
- [Status performance verification](openspec/changes/archive/2026-12-10-streamline-status-state/verification.md)
- [Workspace lifecycle verification](openspec/changes/archive/2026-12-10-retire-workspaces-safely/vpn-rename-verification.md)
- [Architecture and security decisions](docs/architecture.md)
