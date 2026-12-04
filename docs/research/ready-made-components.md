# Ready-made Components — Greenfield MCP Lab

**Reviewed:** 2026-12-04.  
**Purpose:** select mature upstream components and avoid rebuilding their responsibilities inside MCP Lab.

A candidate is not a product dependency until its exact release, license, artifact provenance, compatibility, security posture and required deployment mode have been tested.

## Mandatory Developer Ecosystem

| Component | Native role | Integration decision | Do not build |
|---|---|---|---|
| [Beads](https://github.com/gastownhall/beads) | Task/dependency graph; bd CLI; Dolt-backed state | Use the native CLI for shell-enabled agents. Use upstream beads-mcp for MCP-only clients where needed. Embedded Dolt is the default; qualify server mode only for concurrent writers. | A second task database, issue graph or ready-work scheduler |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec) | Specification-driven change workflow; CLI and agent skills | Use native CLI and skills. Pin the CLI and required Node runtime in the Developer profile. | A second proposal/spec/validation/archive engine |
| [Codebase Memory](https://github.com/DeusData/codebase-memory-mcp) | Native code-intelligence MCP server, CLI and persistent code graph | Use verified upstream binaries and native MCP/CLI interfaces. Keep its SQLite graph and update lifecycle under upstream ownership. | A second parser, symbol index, call graph or graph database |
| [Superpowers](https://github.com/obra/superpowers) | Coding-agent methodology and skills/plugins | Install through supported agent plugin/skill mechanisms; qualify the selected harness (Codex is the initial target). | A daemon, MCP server or competing engineering methodology |

### Important integration distinctions

**Beads**

The upstream README describes Beads as a CLI tool installed once and used across projects. The upstream guidance recommends CLI plus hooks for shell-capable agents; the separate beads-mcp package is intended for MCP-only environments. Beads uses embedded Dolt by default for single-writer use. Server mode is an opt-in for multiple concurrent writers.

- Main project: https://github.com/gastownhall/beads
- MCP integration: https://github.com/gastownhall/beads/tree/main/integrations/beads-mcp
- Architecture: https://github.com/gastownhall/beads/blob/main/docs/architecture/index.md

**OpenSpec**

OpenSpec is a CLI and agent-skill workflow over project files. Its commands cover setup/update, health/context, browsing, validation and archive. The current README documents npm installation requiring Node.js 22.20.0 or later and support for 30+ agent tools. It is not a long-running MCP server.

- Main project: https://github.com/Fission-AI/OpenSpec
- CLI reference: https://github.com/Fission-AI/OpenSpec/blob/main/docs/cli.md
- Supported tools: https://github.com/Fission-AI/OpenSpec/tree/main/docs

**Codebase Memory**

Codebase Memory is a native MCP server and CLI with its own code graph, SQLite-backed store, indexing pipeline, watcher and optional UI. The upstream project publishes native release artifacts and provenance/checksum information. Prefer the verified binary release over compiling its full source tree during every MCP Lab installation.

- Main project: https://github.com/DeusData/codebase-memory-mcp
- Releases: https://github.com/DeusData/codebase-memory-mcp/releases
- Configuration: https://github.com/DeusData/codebase-memory-mcp/blob/main/docs/CONFIGURATION.md

**Superpowers**

Superpowers is a coding-agent plugin/skills framework. Its upstream repository documents marketplace installation for Codex App and Codex CLI, alongside other agent harnesses. It is not a server process. MCP Lab should manage the supported installation path and verify skill discovery, not copy the skills into its MCP Core.

- Main project: https://github.com/obra/superpowers
- Installation and workflow: https://github.com/obra/superpowers#installation

## MCP and transport components

| Component | Decision |
|---|---|
| [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | Use the current stable SDK line and public APIs for the first-party MCP server. The repository's SDK v2.3.0 proof is synthetic only; build and qualify the Greenfield server against the exact pinned release. |
| [OpenAI tunnel-client](https://github.com/openai/tunnel-client) | Use as the only OpenAI tunnel implementation. Do not implement polling, authentication, queueing or response delivery. |
| [Docker Engine and Compose v2](https://docs.docker.com/compose/) | Use for project-local deployment and process lifecycle. Keep the number of services justified by real state, dependency and privilege boundaries. |
| [Git](https://git-scm.com/) | Source history and worktree isolation. Do not wrap Git into a second source-control implementation. |
| [GitHub](https://github.com/github/github-mcp-server) | Prefer the official GitHub MCP server or the existing GitHub integration when remote GitHub operations are required. Keep local Git operations local. |

### Tunnel constraints to qualify

The current tunnel-client documentation describes:

- A required main channel and additional channel-qualified MCP bindings.
- One active tunnel-client instance per tunnel ID for stdio bindings.
- A 120-second hosted request deadline.
- A 10 MiB serialized request/response limit.
- Child restart behavior that can interrupt in-flight calls.

Do not assume the ChatGPT connector exposes arbitrary channel selection merely because the local tunnel-client supports multiple channels. Test the exact ChatGPT path. If channel routing is unavailable, decide between separate connectors/tunnels and a narrow composition adapter; do not add a generic gateway by default.

- Configuration and channels: https://github.com/openai/tunnel-client/blob/master/docs/configuration.md
- Connector routing and limits: https://github.com/openai/tunnel-client/blob/master/docs/connectors.md

## Deployment and gateway alternatives

The current product is a single-operator, project-local installation. Docker Compose plus the native upstream processes is the default.

Do not add Docker MCP Gateway, ToolHive, ContextForge, agentgateway or MCPHub to v1 solely to create a gateway/catalog layer. Reconsider them only if a tested requirement emerges for multi-server routing, multi-user governance, federation or stronger per-server sandboxing that Compose and native processes cannot satisfy.

## Adoption gates

Before pinning any component:

1. Verify the official upstream repository, current stable release and license.
2. Verify artifact checksums/signatures and supported architectures.
3. Test clean installation in the intended container/profile.
4. Verify native CLI/MCP behavior with real operations.
5. Test project-root scoping and path safety.
6. Test state backup and restore.
7. Test independent update and rollback.
8. Measure startup, memory and call overhead.
9. Confirm that MCP Lab adds integration value rather than duplicating upstream functionality.

The version lock must distinguish latest upstream, selected, installed, qualified and active versions. A new upstream release is a candidate, not an automatic upgrade.
