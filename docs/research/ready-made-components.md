# Ready-made Components — Upstream Evaluation

**Reviewed:** 2026-12-05.  
**Policy:** exact versions below are candidates until artifact verification and native workflow tests pass.

## Mandatory Developer Ecosystem

| Component | Candidate | Integration | Do not rebuild |
|---|---:|---|---|
| Beads | 1.3.4 | Native bd CLI; beads-mcp only for MCP-only clients | Task graph, dependency engine, task database |
| OpenSpec | 2.3.0 | Official standalone Linux binary and agent workflows | Proposal/specification/validation/archive engine |
| Codebase Memory | 0.12.1 | Portable native CLI and MCP server | Parser, symbol index, dependency graph, graph database |
| Superpowers | 7.0.2 | Agent plugin/skills pinned to commit 22f0b463e7a5e579904dd6211a520321035526f7 | Skills framework or competing agent methodology |

## Integration details

- Beads uses embedded Dolt by default. Keep the default single-writer design; add a Dolt SQL server only if measured concurrent writes require it. The CLI is the default when agents can execute shell commands. CI verifies the amd64 binary digest and a scratch create/dependency/ready/claim/close plus Dolt-native backup/sync/restore workflow; canonical workspace initialization and remote sync remain pending.
- OpenSpec 2.3.0 publishes standalone Linux x64 and arm64 archives. Use those binaries; Node.js is not required solely to run the standalone distribution. The amd64 standalone artifact and strict change validation are exercised in CI; ARM64 execution and archive lifecycle remain pending.
- Codebase Memory 0.12.1 publishes portable Linux amd64 and arm64 archives. Prefer these over distribution-specific builds. CI verifies the amd64 digest/version, fast indexing, status, graph search, coverage and native STDIO MCP access. The agent-facing server MUST use --tool-profile=scout: it exposes search/trace/file-outline/architecture/index-status/coverage tools but excludes index_repository, delete_project, manage_adr and ingest_traces. Do not expose the default all profile or the analysis profile. MCP Lab owns the managed lifecycle: indexing and status accept only a registered workspace ID, re-resolve its canonical root on every operation, reject symlink-replaced roots, and require a clean Git checkout plus explicit coverage paths. A small atomic receipt outside the workspace binds the graph to the exact Git HEAD, clean-tree state, installed Codebase Memory version/artifact/binary identity, index mode/time and verified coverage. `codebase status --require-fresh` fails closed when the revision, binary or requested coverage no longer matches. This is currently a CLI freshness gate; enforcement on every agent-facing graph call through the Core-level proxy remains pending. Run indexing and maintenance as explicit, bounded one-shot CLI operations with CBM_ALLOWED_ROOT restricted to the selected workspace. Keep cache/runtime state outside Git and disable watcher, auto_watch and auto_index by default. ARM64 execution, signed-checksum verification, incremental reindex and rebuild/recovery remain pending.
- Superpowers is an agent-side plugin. Its upstream README documents the official Codex plugin marketplace path. It must not be modelled as a long-running MCP server.

## Platform components

- Official MCP Python SDK: 2.3.0, pinned in pyproject.toml. The Core uses the actual MCPServer API and CI verifies in-process behavior, real STDIO initialize/list/call and the native upstream MCP workflow.
- OpenAI tunnel-client: 0.0.22 candidate. It remains unqualified until an isolated doctor/stdio/ChatGPT connector test passes. Do not alter any existing production tunnel.
- Docker Compose: intended self-hosted lifecycle mechanism; not yet implemented on the greenfield branch.

## Provenance and lifecycle gates

For each binary: verify the exact release asset digest, supported architecture, license, artifact layout and startup behavior; install side-by-side; run the native workflow; verify backup/restore and rollback; only then promote candidate to qualified/active. The manifest stores both the upstream URL and the GitHub release digest. A new upstream release is a candidate, not an automatic upgrade.
