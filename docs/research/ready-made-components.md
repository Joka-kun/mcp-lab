# Upstream Component Evaluation

**Reviewed:** 2026-12-04  
**Purpose:** choose the smallest maintainable architecture for the greenfield MCP Lab product.

Release versions below were checked against upstream GitHub release metadata on 2026-12-04. They are **candidate pins**, not evidence that MCP Lab has installed or qualified the binaries. The four mandatory projects' LICENSE files were checked and each is MIT.

## 1. Mandatory Developer Ecosystem

| Component | Upstream release | Native form | Verified license | Decision |
|---|---:|---|---|---|
| [Beads](https://github.com/gastownhall/beads) | v1.3.4 — 2026-11-04 | CLI `bd`, embedded Dolt by default; optional `beads-mcp` | MIT | Adopt native CLI; do not build a task database |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec) | v2.3.0 — 2026-12-02 | Standalone CLI and agent workflows; project artifacts are files | MIT | Adopt CLI and native OPSX workflows |
| [Codebase Memory](https://github.com/DeusData/codebase-memory-mcp) | v0.12.1 — 2026-10-16 | Native C binary, SQLite graph, MCP tools and CLI mode | MIT | Adopt native CLI/API; do not build another code graph |
| [Superpowers](https://github.com/obra/superpowers) | v7.0.2 — 2026-11-03 | Agent skills/plugins, no background service | MIT | Adopt upstream skills; do not build a methodology framework |

### Beads

Beads is the authoritative task and dependency engine. It provides hash-based issue IDs, dependencies, blockers, readiness, atomic task claims, hierarchy and persistent task history.

The default embedded Dolt mode is single-writer. Beads also supports a server mode backed by `dolt sql-server` for multiple concurrent writers. MCP Lab should start with embedded Dolt and serialize local mutations; only add server mode when measured multi-writer concurrency justifies the extra process.

For shell-capable agents, upstream recommends CLI plus its agent instructions/hooks over the separate `beads-mcp` server. Use the MCP server only for genuinely MCP-only clients. MCP Lab's default adapter therefore calls `bd` with bounded argv, not a second Beads MCP server.

Initialize project-owned state with an explicit `BEADS_DIR` under the MCP Lab state root and avoid silently changing global agent configuration. The task database remains Beads-owned; do not mirror its tasks in Markdown or GitHub Issues.

### OpenSpec

OpenSpec is file-based and agent-driven. Its CLI scaffolds changes, provides status/instructions and validates/archives artifacts; the agent authors proposal, delta specs, design and task files. The current OPSX lifecycle is flexible rather than a competing task tracker.

The v2.3.0 release provides Linux x64 and arm64 standalone archives and a SHA256SUMS manifest. MCP Lab should use the pinned binary and native OpenSpec workflow, keep project artifacts in `openspec/`, and archive only after implementation evidence exists.

### Codebase Memory

Codebase Memory is a native C implementation with a SQLite-backed graph, 17 MCP tools and a CLI mode exposing the native operations. It supports indexing, structural and semantic search, source snippets, call/data-flow traces, change detection, graph comparison and coverage checks. It requires no hosted service or API key for local indexing and graph queries.

The v0.12.1 Linux release archives are approximately 48.6 MB (amd64) and 48.2 MB (arm64). The release also publishes `checksums.txt` and a signed checksum bundle. This is a manageable Developer-profile dependency, but it should not be included in the minimal Core image.

Use its native CLI and SQLite store. Set `CBM_ALLOWED_ROOT` to the selected workspace and `CBM_CACHE_DIR` under MCP Lab state. Disable the optional UI and automatic watcher unless the operator explicitly enables them. Do not commit the optional `.codebase-memory/graph.db.zst` snapshot by default; upstream documents the risk of large Git history growth when it is rewritten frequently.

**Freshness is a hard contract:** a successful fresh `index_repository` call is required for the exact revision. `index_status` describes the project root and current Git context but is not, by itself, proof that the indexed records were produced from that revision. Verify the successful indexing result, expected Git SHA and `check_index_coverage` before using graph results to justify a change.

### Superpowers

Superpowers is a skills/plugin framework, not a server. It supplies brainstorming, writing/executing plans, TDD, systematic debugging, verification-before-completion, code review, worktree and subagent workflows.

Pin v7.0.2 to commit `22f0b463e7a5e579904dd6211a520321035526f7`. Use the upstream-supported installation path for each agent. Codex App and Codex CLI currently support installation through the official plugin marketplace. Do not fork or copy the skills into a parallel MCP Lab framework, and do not invent a background daemon.

## 2. Platform foundations

| Component | Current upstream pin | Use | Qualification state |
|---|---:|---|---|
| [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | v2.3.0 — 2026-10-02 | Canonical MCP server/client implementation | Synthetic SDK probe passed in existing CI; actual greenfield server pending |
| [OpenAI tunnel-client](https://github.com/openai/tunnel-client) | v0.0.22 — 2026-12-02 | ChatGPT Secure MCP Tunnel transport | Candidate only; existing scaffold still pins v0.0.20 |
| Docker Engine + Compose v2 | Host-supported stable versions | Process/container lifecycle | Existing Compose scaffold checks only; clean-room product deployment pending |
| Git + GitHub | Native tools | Source history, PRs and CI | Use native APIs; no duplicate source-of-truth |

The MCP 2026-07-28 specification introduces a stateless protocol core, self-describing requests, cacheable list results and authorization hardening. The official Python SDK v2.3.0 supports that revision and earlier protocol revisions. The current isolated SDK probe is not a substitute for end-to-end testing of the actual MCP Lab server and its tools.

The official tunnel-client v0.0.22 release provides Linux amd64 and arm64 assets. Its deployment documentation requires outbound HTTPS to `api.openai.com:443` for `/v1/tunnels/*`; the tunnel itself requires no inbound port. Keep the tunnel-client responsible for tunnel authentication and response delivery rather than reimplementing those functions.

## 3. Artifact footprint and supply-chain policy

The current Linux release archives give an initial download-size estimate for the Developer profile:

| Component | Linux amd64 archive | Linux arm64 archive | Verification source |
|---|---:|---:|---|
| Beads v1.3.4 | 53,448,333 bytes | 49,521,796 bytes | Upstream `checksums.txt` |
| OpenSpec v2.3.0 | 42,641,057 bytes | 42,432,418 bytes | Upstream `SHA256SUMS` |
| Codebase Memory v0.12.1 | 48,587,785 bytes | 48,208,180 bytes | Upstream `checksums.txt` and signed bundle |
| OpenAI tunnel-client v0.0.22 | 29,583,008 bytes | 26,998,549 bytes | Upstream `SHA256SUMS.txt` |

These are compressed archive sizes, not installed image sizes or runtime memory measurements. The three mandatory binaries together add roughly 145 MB of compressed downloads on Linux amd64 before dependencies and extracted files. This is why they belong in a separately built Developer profile, not the minimal Core image.

Supply-chain rules:

1. Pin exact release tags/versions and platform asset names.
2. Download only the selected asset for the target architecture.
3. Verify against the upstream checksum manifest; verify signed bundles where published.
4. Keep license and SBOM material with the component inventory.
5. Never execute a floating `curl | bash` installer as the product's trust root.
6. Store the installed version and artifact digest in MCP Lab's component state.
7. Install a new version side-by-side, run component contract tests, then atomically activate it.
8. Keep the previous verified version for rollback.
9. A component update must not silently update another component.

The candidate versions and source manifest URLs are recorded in [components.lock.json](../../versions/components.lock.json). The manifest deliberately marks product qualification as pending until installation and end-to-end verification are performed.

## 4. Build versus adopt

| Capability | Adopt | Build in MCP Lab |
|---|---|---|
| Task/dependency engine | Beads | Thin scoped adapter, lifecycle and backup integration |
| Specification/change workflow | OpenSpec | Product-level conventions and acceptance evidence |
| Code graph/indexing | Codebase Memory | Revision/coverage gate and bounded adapter |
| Agent methodology | Superpowers | Supported-agent discovery and version management |
| MCP protocol | Official MCP SDK | MCP Lab tool contracts and authorization |
| ChatGPT tunnel | Official tunnel-client | Configuration, diagnostics and lifecycle integration |
| Source history and collaboration | Git/GitHub | Safe project-scoped workflows |
| Container lifecycle | Docker Compose | Small installer/doctor/backup/rollback control plane |
| Infrastructure operations | Native Linux, Docker and OpenSSH interfaces | Named, bounded capability adapters and privilege-separated helper |

Do not build another task database, specification engine, code graph, skill framework, generic MCP gateway, service mesh, broker or admin dashboard.

## 5. Gateway and orchestration alternatives

The previous gateway-first hypothesis is not the selected architecture. MCP Lab needs one canonical product MCP endpoint, but its Developer components expose native CLI interfaces. A small adapter runner is sufficient; it does not need to become a generic MCP federation layer.

- **Docker MCP Gateway:** useful when containerized multi-server routing/catalogue/secrets are required; not needed for this single-operator Core and would add a second gateway.
- **ToolHive:** useful for isolated MCP server workloads; its vMCP gateway path is oriented toward the Kubernetes Operator, which is not the default local deployment.
- **MCPHub:** offers groups, credentials, UI and multi-server routing but adds a broader control plane and runtime dependencies than this product needs.
- **IBM ContextForge / agentgateway:** valuable for federation, multi-user governance and enterprise edge routing; outside the initial single-owner product requirement.

Re-evaluate these only when a concrete acceptance test demonstrates that the single Core and native adapters cannot meet the requirement.

## 6. Outstanding qualification

This review establishes candidate choices, not completed installation or security certification. Still required:

- install and exercise each pinned component on clean Linux amd64 and arm64 environments;
- verify exact checksums/signatures and license/SBOM inventory;
- test Beads embedded concurrency and optional server-mode behavior;
- run OpenSpec CLI validation and archive a real implemented change;
- index MCP Lab with Codebase Memory and prove exact-revision freshness/coverage;
- verify Superpowers discovery and use in supported agent harnesses;
- qualify MCP SDK 2.3.0 with the real MCP Lab server, tunnel-client and local agents;
- measure startup, memory, CPU, indexing latency, tool latency and image sizes;
- test independent update, backup, restore and rollback.

## Upstream references

- https://github.com/gastownhall/beads
- https://github.com/Fission-AI/OpenSpec
- https://github.com/DeusData/codebase-memory-mcp
- https://github.com/obra/superpowers
- https://github.com/modelcontextprotocol/python-sdk
- https://modelcontextprotocol.io/specification/2026-07-28
- https://github.com/openai/tunnel-client
- https://github.com/docker/mcp-gateway
- https://github.com/stacklok/toolhive
- https://github.com/samanhappy/mcphub
- https://github.com/IBM/mcp-context-forge
- https://github.com/agentgateway/agentgateway
