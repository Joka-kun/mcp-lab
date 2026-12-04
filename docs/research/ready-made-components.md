# Ready-Made Components — Greenfield Review

**Reviewed:** 2026-12-04  
**Decision:** adopt mature upstream components; keep MCP Lab Core small.

## Executive decision

The best architecture is a modular monolith with one canonical MCP Core, an official tunnel-client, a small operator CLI, and native upstream developer tools installed by a dedicated Developer profile.

Do not build another gateway, task database, specification engine, source indexer or agent methodology.

## Mandatory Developer Ecosystem

| Component | Reviewed release | Native responsibility | Decision |
|---|---:|---|---|
| Beads | 1.3.4 stable | Task/dependency graph, blockers, readiness, claims and persistent agent task memory | Adopt native CLI and embedded Dolt |
| OpenSpec | 2.3.0 | Requirements, change proposals, technical specs, plans, validation and archival | Adopt standalone binary and native skills |
| Codebase Memory | 0.12.1 | Local code graph, indexing, symbols, dependencies, impact and tests | Adopt native C binary and CLI/MCP interface |
| Superpowers | 7.0.2 | Agent skills, planning, TDD, debugging, review and subagent methodology | Adopt native agent plugin; no service |

All four upstream LICENSE files were inspected and declare MIT. Exact artifact hashes for Linux amd64/arm64 and the Superpowers source commit are recorded in versions/developer-ecosystem.lock.json.

### Beads — important release qualification

Stable v1.3.4 was published 2026-11-04. The v1.4.0 release-candidate line is not the stable release. Its published notes describe a one-way schema-v74 migration from the 1.3 line; rollback requires restoring a backup. Pin v1.3.4 until a stable 1.4 release is published and MCP Lab has tested upgrade, backup and restore on a copied database.

Beads is a native CLI with embedded Dolt storage. It does not require MCP Lab to add PostgreSQL, Redis, a second task store or a Dolt service.

### OpenSpec — standalone and agent-native

v2.3.0 was published 2026-12-02. Its standalone Linux binaries do not require Node.js. Its lifecycle actions are agent instructions that use the agent's existing tools; they are not background jobs and do not enforce CI gates. Therefore OpenSpec validation and MCP Lab acceptance tests remain separate.

### Codebase Memory — native graph, not another MCP Lab subsystem

v0.12.1 provides a native C runtime, local graph/indexing and MCP/CLI interfaces. It has no hosted API requirement for local indexing. Its own daemon coordinates sessions, watchers and indexing; this is upstream-owned behavior, not a reason to create another MCP Lab service. Disable watcher and optional UI by default, use an explicit allowed root and trigger indexing on demand. Record the Git revision and verify coverage/freshness before declaring an index current.

### Superpowers — agent plugin, not a server

v7.0.2 is an agent skills/methodology framework. Its upstream repository provides native plugin manifests and installation paths for supported harnesses. Install it using each agent's native plugin marketplace/installer. Do not copy its skills into a new MCP Lab service or run it as a daemon. The v7.0.2 tag is unsigned, so the component lock pins the exact commit.

## MCP Core and transport

### Official MCP Python SDK

The official Python SDK v2.3.0 is the current stable v2 line. It supports the 2026-07-28 protocol revision and earlier clients, with STDIO and Streamable HTTP. v1.x is maintenance-only. Greenfield Core should target v2.3.0 rather than retain the old 1.x compatibility hold.

### OpenAI tunnel-client

Use the official OpenAI tunnel-client as the ChatGPT transport. It already owns tunnel authentication, polling, response delivery and local MCP process startup. Do not implement a second tunnel poller or response queue. v0.0.22 was published 2026-12-02; its release assets have per-architecture digests. Qualification must still include an isolated doctor/stdio test before production promotion.

## Architecture alternatives

| Option | Benefits | Costs | Decision |
|---|---|---|---|
| One Core + native upstream CLIs | Small, direct, replaceable, single product install | Requires thin adapters and explicit lifecycle integration | Select |
| Generic MCP gateway aggregating all upstream servers | Federation, central routing and server catalog | Another registry/session/auth layer; duplicates the current single-server tunnel topology | Reject for initial product |
| Four independently configured MCP servers | Maximum upstream autonomy | Splits setup, credentials, authorization, health and client configuration | Keep as an explicit advanced option only |

## Other infrastructure candidates

| Project | Useful strengths | Why not in initial Core |
|---|---|---|
| Docker MCP Gateway | Isolated upstream MCP containers and catalog | Another gateway; no measured multi-server requirement |
| ToolHive | Container isolation and MCP lifecycle | Useful for specific high-risk backends; adds another runtime boundary |
| IBM ContextForge | Registry, federation and enterprise governance | Broader multi-user control plane than the initial single-operator product needs |
| agentgateway | Advanced routing, policy, OAuth and federation | Edge gateway is not required for local stdio plus official tunnel |
| MCPHub | Multi-server endpoints, groups and dashboard | Adds another server catalog/control plane and broader runtime |

These remain optional future choices, not dependencies.

## Build versus adopt

### Adopt

- Official MCP SDK and OpenAI tunnel-client.
- Beads, OpenSpec, Codebase Memory and Superpowers.
- Git/GitHub, Docker/Compose and OpenSSH.
- Mature standard-library and security/testing packages where needed.

### Build only

- MCP Lab Core and its product-specific tools.
- Thin native CLI adapters with typed schemas, fixed argv and bounded execution.
- Per-capability authorization and audit policy.
- Installation/profile/component lifecycle and recovery.
- Git-revision-bound index freshness receipts.
- A small acceptance coordinator that checks native evidence before the supported completion workflow.

### Do not build

- A second issue/task database.
- A competing specification/change engine.
- A code parser, symbol graph or indexer.
- An agent methodology/skills framework.
- A generic MCP gateway, service mesh, message broker or multi-agent scheduler without measured need.

## Source references

- Beads release: https://github.com/gastownhall/beads/releases/tag/v1.3.4
- Beads FAQ: https://github.com/gastownhall/beads/blob/main/docs/reference/faq.md
- OpenSpec release: https://github.com/Fission-AI/OpenSpec/releases/tag/v2.3.0
- OpenSpec CLI: https://github.com/Fission-AI/OpenSpec/blob/main/docs/cli.md
- OpenSpec installation: https://github.com/Fission-AI/OpenSpec/blob/main/docs/installation.md
- Codebase Memory release: https://github.com/DeusData/codebase-memory-mcp/releases/tag/v0.12.1
- Codebase Memory configuration: https://github.com/DeusData/codebase-memory-mcp/blob/main/docs/CONFIGURATION.md
- Superpowers release: https://github.com/obra/superpowers/releases/tag/v7.0.2
- Official MCP Python SDK: https://py.sdk.modelcontextprotocol.io/
- MCP Python SDK releases: https://github.com/modelcontextprotocol/python-sdk/releases
- Official OpenAI tunnel-client: https://github.com/openai/tunnel-client
