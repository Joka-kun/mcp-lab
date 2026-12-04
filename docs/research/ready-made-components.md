# Ready-made Components — Greenfield Build-vs-Adopt Review

**Reviewed:** 2026-12-04  
**Decision:** adopt mature upstream components; build only the minimal MCP Core and integration/policy adapters.

## Mandatory Developer Ecosystem

| Project | Pinned candidate | Native role | Decision |
|---|---:|---|---|
| [Beads](https://github.com/gastownhall/beads) | 1.3.4 stable | Tasks, dependencies, blockers, readiness and claims | Adopt native `bd` CLI and Dolt |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec) | 2.3.0 | Requirements, proposals, specs, validation and archive | Adopt standalone CLI and agent skills |
| [Codebase Memory](https://github.com/DeusData/codebase-memory-mcp) | 0.12.1 | Repository indexing, symbols, relationships, impact and test discovery | Adopt native binary/CLI/graph |
| [Superpowers](https://github.com/obra/superpowers) | 7.0.2 | Agent-side engineering skills and workflows | Adopt native plugins/marketplaces |

All four upstream repositories declare MIT licensing. Linux amd64/arm64 binary assets are SHA-256 pinned; Superpowers is pinned to commit `22f0b463e7a5e579904dd6211a520321035526f7`.

### Beads

- Pin stable v1.3.4; do not use the 1.4 release candidate until stable and rollback are qualified.
- Embedded Dolt is the single-writer default; server mode supports multiple concurrent writers.
- Use native tasks, dependencies, readiness and atomic claims.
- The official `beads-mcp` adapter exists. MCP Lab's Core is already the canonical MCP server, so the initial design uses a small adapter over native `bd` rather than a second gateway.
- No second task database or direct Dolt data editing.

### OpenSpec

- Use the standalone v2.3.0 binary; avoid adding Node.js to the Core image.
- Use native init/new/status/show/validate/archive workflows.
- Run `openspec validate --all --strict` in CI.
- Lifecycle actions are agent instructions, not CI enforcement.

### Codebase Memory

- Use the native portable binary and CLI; use its own graph.
- `index_status` reports current project/Git context but does not alone prove the graph's indexed revision.
- Index a clean detached worktree at an exact commit; verify successful indexing, coverage and representative symbol queries; record a separate freshness receipt.
- Restrict indexing to enrolled roots with `CBM_ALLOWED_ROOT`.

### Superpowers

- Use original skills and plugin manifests; do not fork or rewrite.
- Install per supported agent using its native marketplace/plugin mechanism.
- Codex App/CLI and Claude Code have upstream marketplace paths; other harnesses use their own documented commands.
- No background service.

## Platform foundations

| Area | Adopt | Build |
|---|---|---|
| MCP | Official Python SDK | Small canonical server, tool policy and capability registry |
| ChatGPT transport | Official OpenAI tunnel-client | Project-local configuration and diagnostics |
| Local agents | MCP STDIO | Safe launcher/config generation |
| Linux/remote access | OpenSSH, procfs/sysfs and native interfaces | Scoped allowlisted adapters and host enrollment |
| Docker | Docker Engine API and Compose | Read-only API boundary and confirmed mutation policy |
| Files | Native filesystem/Git | Project-root sandbox, no-follow path checks and bounded operations |
| Git collaboration | Git and GitHub | Evidence binding and workflow integration |
| Security | Gitleaks and pinned hashes | CI policy and release gates |

## Architecture comparison

1. Minimal custom MCP platform using native upstream tools.
2. **Selected:** integrated modular platform using mature components and thin adapters.
3. Rejected: distributed microservices or generic MCP gateway; no measured need.

Build only the Core, typed adapters, authorization, safe filesystem/SSH/Docker boundaries, lifecycle and evidence receipts. Keep Superpowers plugin runtime, optional Dolt server mode, CI and local LLM runtimes outside the default Core. Reject duplicate task/spec/code-index databases, generic shell, raw Docker socket, Redis, Kubernetes and message broker.

Start from raw repository source, lockfiles, Docker/Compose, CI and tests; inspect upstream release metadata, source docs, licenses and binary behavior. Verify with real CLI/MCP workflows, clean-room installation, security, update/rollback, backup/restore and repeatable benchmarks.

The previous migration-oriented component inventory is retained at [archive](../archive/migration-scaffold-ready-made-components.md); it is historical, not the product selection.
