> Historical record — superseded on 2026-12-04. Retained as evidence from the Docker/migration scaffold, not as a product requirement. The active greenfield architecture is [docs/architecture.md](../architecture.md); the active roadmap is [ROADMAP.md](../../ROADMAP.md).

# Migration-scaffold component research (archive)

# Review of ready-made self-hosted MCP components

**Reviewed:** 2026-12-04
**Scope:** select the smallest reliable runtime and deployment stack for MCP Lab.

This is an initial comparison. A candidate is not adopted until its exact release, license, security posture, supported deployment mode and compatibility with the current tool contract have been tested.

## Existing decision already made

The clean-sheet review in [PR #1](https://github.com/Joka-kun/mcp-lab/pull/1) compared a custom gateway with direct binding to the official OpenAI tunnel-client. The custom gateway prototype is retained as research only.

The selected v1 architecture is:

- one canonical MCP server;
- official tunnel-client for ChatGPT transport;
- thin local CLI;
- Docker Compose for project-local deployment;
- standard stdio for local agents and SSH stdio for remote agents.

This avoids implementing another JSON-RPC server, tunnel poller, session manager, response-delivery path and duplicate tool registry. Revisit a gateway only if a real requirement emerges for stable tool facade across multiple incompatible backends or multi-server federation.

## Candidate comparison

| Project | Strengths | Possible MCP Lab use | Decision |
|---|---|---|---|
| [Docker MCP Gateway](https://github.com/docker/mcp-gateway) | MIT; latest v0.44.3 (2026-10-26), marked prerelease by GitHub. Its CLI plugin runs in Docker Desktop or independently and provides isolated container servers, catalog, secrets and OAuth. | Optional catalog and isolated upstream servers if multiple backends become necessary. | Do not add to v1: it is another gateway, duplicates the selected direct tunnel-client binding, and the current release line is prerelease. Revisit only against a measured multi-server requirement. |
| [ToolHive](https://github.com/stacklok/toolhive) | Apache-2.0; latest v0.76.0 (2026-12-04). Local UI/CLI runtime isolates MCP servers in containers; the vMCP gateway is part of the Kubernetes Operator path, not the normal local CLI path. | Candidate for a backend that needs a separate container/security boundary. | Keep optional. It is not a direct replacement for the single Compose-managed canonical server and stdio tunnel. Review current operator advisories before any Kubernetes adoption. |
| [IBM ContextForge](https://github.com/IBM/mcp-context-forge) | Latest stable v1.1.2 (2026-11-25); full gateway/registry/admin UI, MCP subscriptions, A2A Agent Cards, SigV4 and Redis Cluster support. | Reference if the product later needs multi-user governance, federation or a shared registry. | Too broad for a single-owner install; do not adopt without a measured multi-user/federation requirement. |
| [agentgateway](https://github.com/agentgateway/agentgateway) | MCP/A2A/LLM proxy, federation, OAuth, policy, rate limiting, TLS and telemetry. | Possible future edge proxy if MCP Lab later needs federation, multiple upstream gateways or advanced traffic policy. | Not a v1 dependency. |
| [MCPHub](https://github.com/samanhappy/mcphub) | Apache-2.0; latest stable v1.3.5 (2026-12-02). Provides stable multi-server endpoints, groups, per-user credentials, OAuth, dashboard, logs, health and hot-swappable config; PostgreSQL/pgvector is optional database mode. The default Docker image includes Node.js, Python, uv, Git and build tools. | Strongest ready-made option if multi-server routing, dashboard and per-user access become real product requirements. | Do not adopt for current v1: it adds a web/control plane and broad runtime, but does not replace MCP Lab's domain-specific tools or OpenAI tunnel-client. Keep as an optional future gateway. |

## Components to adopt

| Capability | Selected approach |
|---|---|
| Container build and process lifecycle | Docker Engine + Docker Compose v2. |
| ChatGPT tunnel and response delivery | Official OpenAI tunnel-client. |
| MCP protocol | Official MCP Python SDK, pinned and qualified against the actual imported runtime. |
| Local-agent protocol | Standard MCP stdio; SSH stdio for a remote host. |
| Secret scanning | Pinned Gitleaks in CI and the migration container. |
| Host launcher | Small POSIX shell dispatcher that only scopes and invokes this checkout's Compose project. |
| Operator workflow | Thin Python CLI inside the pinned container image. |
| Tool behavior and tool schemas | The canonical imported MCP runtime; no second copy of tool logic. |

## Build only where MCP Lab has product-specific requirements

- The small CLI that coordinates the project's own setup, config, verification and recovery.
- The source-admission and copy-only staging pipeline that imports the exact selector-approved runtime.
- The compatibility verifier and deterministic tool catalogue.
- The capability/readiness map that explains each tool's permissions, credentials and prerequisites.
- The backup/update/rollback workflow for MCP Lab's project-local state.

Do not build a generic MCP gateway, container orchestrator, admin dashboard, service mesh or database layer merely to make the architecture look complete.

## Evaluation gates before adopting another project

1. Does it remove more code and operational burden than it adds?
2. Can it preserve the exact 41/42-tool contract and tool schemas?
3. Does it support the selected stdio-first tunnel and local-agent model?
4. Does it add a new gateway or registry that duplicates an existing one?
5. What privileges, host mounts, network exposure and credentials does it require?
6. What is its CPU/RAM footprint on a small self-hosted server?
7. Are license, release cadence, security advisories and dependency provenance acceptable?
8. Can it be pinned, tested, upgraded and rolled back reproducibly?
9. Does it support the architectures we actually qualify?
10. Can a friend deploy and operate it without needing to understand the upstream internals?

## Upstream references

- Docker MCP Gateway: https://github.com/docker/mcp-gateway
- ToolHive: https://github.com/stacklok/toolhive
- ToolHive architecture: https://github.com/stacklok/toolhive/blob/main/docs/arch/00-overview.md
- IBM ContextForge: https://github.com/IBM/mcp-context-forge
- ContextForge deployment: https://github.com/IBM/mcp-context-forge/blob/main/docs/docs/deployment/index.md
- agentgateway: https://github.com/agentgateway/agentgateway
- MCPHub: https://github.com/samanhappy/mcphub
- Official MCP Python SDK: https://github.com/modelcontextprotocol/python-sdk
- OpenAI tunnel-client: https://github.com/openai/tunnel-client

## Optional developer workflow pack (source review, 2026-12-04)

The existing runtime already delegates task management, specification validation and code indexing to native tools. Keep their native interfaces; do not adopt a second project/task platform merely to replace historical orchestration code. For clean installation, prefer direct native commands behind narrowly scoped adapters and retain only MCP Lab-specific authorization and engineering acceptance evidence.

- Beads: https://github.com/steveyegge/beads — native task/dependency operations; compare the exact pinned CLI and storage contract.
- OpenSpec: https://github.com/Fission-AI/OpenSpec/blob/main/docs/cli.md — native validation/change/archive commands.
- codebase-memory-mcp: https://github.com/DeusData/codebase-memory-mcp — native index and graph operations; qualify exact coverage/freshness contract before replacement or upgrade.
- Git and Docker/Compose: reuse native source and job lifecycle primitives. No broad Docker socket mount in the MCP core.
- Superpowers: optional agent guidance, not a server daemon.

These are existing source dependencies, not newly approved product dependencies. Their source defaults are not evidence of latest releases or qualified distributable artifacts. See [the capability inventory](../tool-capability-inventory.md) for decomposition and test gates. No new framework is recommended.


## Dependency lock generation (2026-12-04)

The Home Lab source freeze retains 30 exact-version entries and no package hashes (SHA-256 `5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11`); it is provenance input, not the product install lock. MCP Lab excludes installer-only `pip==24.0`, resolves the remaining 29 application pins into a universal SHA-256 lock with uv 0.13.13, and verifies 498 unique hashes plus binary-wheel coverage on Linux amd64 and arm64. The migration stager validates the source freeze and copies only the reviewed product lock. Keep `--require-hashes`; do not weaken integrity checks to accommodate the source freeze.

**Selected build-only compiler: uv v0.13.13.**

- The official GitHub release metadata identifies v0.13.13 as the latest stable release on 2026-12-04 and publishes Linux x86_64 and aarch64 standalone binaries with SHA-256 digests. The release assets are MIT OR Apache-2.0 licensed.
- Pin the compiler binary itself, not just its version:
  - linux/amd64: uv-x86_64-unknown-linux-gnu.tar.gz, SHA-256 f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9.
  - linux/arm64: uv-aarch64-unknown-linux-gnu.tar.gz, SHA-256 0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e.
- uv pip compile emits pip-compatible requirements and supports --generate-hashes, --no-build (wheel-only resolution), --python-version and --python-platform. Use a fixed Python 3.12.16 target and a Linux platform triple; keep the compiler out of both product images and operator runtime.
- The previous pip-tools 7.7.0 option has an additional pip>=26.2.2 compatibility requirement and a Python-package toolchain. Prefer the single checksum-pinned uv binary rather than upgrading or coupling the product image's bundled pip to the lock generator.
- The source freeze includes pip==24.0, but a source-wide search found no runtime import pip, from pip, pip._internal or python -m pip calls. Treat pip as installer tooling supplied by the digest-pinned Python base image, not as an application dependency. Build the application input from the remaining 29 exact package pins; retain the original source-lock digest as provenance metadata.
- Prefer uv's --universal resolution for one Python 3.12.16 requirements file across platforms, then prove actual wheel/hash coverage for linux/amd64 and linux/arm64 with pip download --require-hashes --only-binary=:all: using the full compatible tag set (manylinux_2_34, manylinux_2_28, manylinux2014 and manylinux_2_17) for the pinned Debian Bookworm/glibc 2.36 base. If universal resolution introduces unwanted markers or either architecture lacks a compatible wheel, keep explicit architecture locks and select by BuildKit TARGETARCH; do not assume cross-architecture wheel hashes.
- The migration stager must remain offline: compare the source freeze (minus installer-only pip) to the committed input pins, verify the generated lock digest and copy the reviewed lock byte-for-byte. The lock-generation script may use the pinned uv binary in CI/developer tooling; it must not run inside the runtime image.
- Keep pip install --require-hashes and pip check in candidate and final runtime targets. Add --only-binary=:all: after proving wheel availability on both supported architectures so no unpinned source-build dependency is fetched.

The 29-pin `lock-input/requirements.in` and 42,908-byte universal hash lock are committed and qualified: CI regenerates the lock byte-for-byte, verifies 29 applicable binary wheels for each Linux architecture, and the migration stager checks the source freeze and stages only the product lock. The lock compiler now fetches uv through the same checksum-pinned Python-standard-library artifact helper used by Docker build stages; its separate curl/tar/sha256sum path has been removed. CI #352 and Secret scan #703 passed on implementation head `e4b078c`. Runtime source admission remains blocked by the independently documented Compose adapter provenance mismatch.

Upstream references:
- uv pip compilation and hash generation: https://docs.astral.sh/uv/pip/compile/
- uv CLI flags: https://docs.astral.sh/uv/reference/cli/#uv-pip-compile
- uv v0.13.13 release assets and checksums: https://github.com/astral-sh/uv/releases/tag/0.13.13
- pip hash-checking mode: https://pip.pypa.io/en/stable/topics/secure-installs/

## Artifact reservation metadata: SQLite alternative (2026-12-04)

The current reservation provider is a custom file-backed state machine with JSON records, directory locks, durable markers and explicit crash-recovery transitions. The Python standard-library sqlite3 module is a credible alternative for reservation metadata, uniqueness and quota accounting: keep large chunks and immutable quarantine objects as files, while using SQLite transactions/WAL for session state. This could reduce custom marker/locking code without adding a service or runtime dependency.

Do not switch on code-size grounds alone. A SQLite candidate must pass crash-injection between file publication and DB commit, multi-process reservation/chunk races, quota and expiry invariants, owner/mode checks, backup/restore and corruption recovery. Preserve descriptor-relative O_NOFOLLOW file operations for payloads. Treat this as an experiment, not an adopted dependency.

## Upstream release and capability-level re-check (2026-12-04)

Release metadata and upstream documentation were rechecked on 2026-12-04. A newer release is a candidate, not an automatic upgrade.

| Component | Verified status | MCP Lab decision |
|---|---|---|
| [OpenAI tunnel-client](https://github.com/openai/tunnel-client/releases/tag/v0.0.22) | Stable v0.0.22 released 2026-12-02. MCP Lab's active baseline remains v0.0.20; v0.0.22 is already recorded as a candidate. | Keep the official client. Qualify v0.0.22 in an isolated profile with checksum, doctor, stdio smoke and rollback evidence; do not promote it just because it is latest. |
| [MCP reference servers](https://github.com/modelcontextprotocol/servers) | Latest bundle v2.6.0 (2026-11-27) includes security fixes across filesystem, Git and fetch servers. The Git server is still described as early development and requires MCP Python SDK 2.x; filesystem has explicit command-line directory allowlists and read-only options. | Consider only for narrow single-host capability packs. They are not drop-in replacements for MCP Lab's host-selecting multi-host operations; filesystem has broader write/move/delete capabilities and Git has write tools. Require read-only mounts, pinned packages and adversarial path/permission tests. |
| [GitHub MCP Server](https://github.com/github/github-mcp-server) | Official MIT-licensed server supports GitHub repository, issue/PR, Actions and code/security workflows through remote or local deployment. | Prefer upstream over a new GitHub API adapter if remote GitHub capabilities are needed. It does not replace local Git or host access; enable only required toolsets and least-privilege credentials. |

## MCP SDK and FastMCP boundary review (2026-12-04)

### Evidence from the actual source

The legacy runtime's framework coupling is concentrated in `server.py`:

- It is the only runtime file importing `mcp.server.fastmcp` and `mcp.types`.
- It is the only file accessing the private `_tool_manager` and `_mcp_server` attributes.
- The 38 registrar modules receive the server object as an argument and register through its tool API; they do not import FastMCP or MCP SDK types directly.
- No resource, prompt or custom-route registration calls were found in the runtime modules.

The current server uses the private tool manager to retrieve Tool objects for grouped dispatch, then removes the original tool names. It also uses the private low-level server to filter the control-plane's bare `server/discover` stdio probe. These are concentrated maintenance risks, not a reason to rewrite all 38 registrars.

### Upstream options

| Option | Verified upstream state | Architectural assessment |
|---|---|---|
| [Official MCP Python SDK v2.3.0](https://github.com/modelcontextprotocol/python-sdk/releases/tag/v2.3.0) | Stable, MIT. Adds dual-era protocol support and native modern `server/discover`. Its `MCPServer` exposes public tool registration, removal, listing, calling and stdio APIs. The old FastMCP import was removed/renamed to `MCPServer`; protocol types moved to `mcp_types`. | Preferred migration candidate for public APIs and protocol compatibility, not for dependency reduction. It has no public `get_tool`; a two-instance in-process pattern avoids that gap. |
| [FastMCP v3.4.12](https://github.com/PrefectHQ/fastmcp/releases/tag/v3.4.12) | Latest stable 3.x reviewed. Its slim package depends on MCP SDK 1.x (`mcp<2`). | Preserves a FastMCP-style API but remains on the old protocol line; it does not solve the modern discovery/legacy probe boundary. Not a useful upgrade target for this issue. |
| [FastMCP v4.2.7a3](https://github.com/PrefectHQ/fastmcp/releases/tag/v4.2.7a3) | Pre-release. Its slim package depends on MCP SDK 2.x and exposes public `get_tool`/tool-call methods. | Easiest FastMCP-shaped migration and a useful reference, but a pre-release plus a larger framework surface is not appropriate for the stable friend-facing product. Do not adopt it for v1. |

### Protocol behavior verified by the POC

The SDK v2 dual-era stdio loop distinguishes the modern protocol from the legacy protocol using the first request:

- A modern `server/discover` request must carry `params._meta` with `io.modelcontextprotocol/protocolVersion=2026-07-28` and `io.modelcontextprotocol/clientCapabilities`. Streamable HTTP also requires matching `MCP-Protocol-Version` and `Mcp-Method` headers.
- The current control-plane probe is a bare `server/discover` request with ID `openai-mcp-discover` and no modern envelope. The SDK returns JSON-RPC `-32601 Method not found` under the legacy path; the same stdio connection then successfully completes `initialize`, `notifications/initialized` and `tools/list`. This is the behavior the old private stdio filter was preserving.
- The committed [SDK v2 probe](https://github.com/Joka-kun/mcp-lab/blob/feat/lean-runtime-migration/scripts/probe_mcp_sdk_v2.py) checks both modern and legacy paths, the default localhost Host allowlist, and rejection of an untrusted Host. CI #259 passed.

This supports removing the custom filter in a future v2 migration, but not from the current v1 runtime. The exact deployed tunnel-client request sequence and the admitted runtime still need end-to-end verification.

### Grouped-tool design

Prototype two in-process `MCPServer` instances. Register all 38 source modules on an internal registry server that is never run or exposed as a transport. Build group descriptions from its public `list_tools()` result; each public grouped wrapper dispatches through the internal server's public `call_tool(original_name, arguments)`. The external server registers only grouped wrappers and is the only server passed to `run_stdio_async()`. A read-only scan of all 51 selected runtime files found no MCP SDK `Context`-annotated tool functions, so the exact current source does not require context forwarding.

The SDK v2 `call_tool()` returns `CallToolResult`, and its result converter preserves a returned `CallToolResult` unchanged ([call implementation](https://github.com/modelcontextprotocol/python-sdk/blob/v2.3.0/src/mcp/server/mcpserver/server.py), [result conversion](https://github.com/modelcontextprotocol/python-sdk/blob/v2.3.0/src/mcp/server/mcpserver/utilities/func_metadata.py)). This avoids private tool objects and prevents direct-call bypass: original names do not exist on the public server. It adds one in-process registry object, not another process or service. `Context` occurrences in the source are project-defined `SupercedeContext` and `EngineContext`, not MCP SDK context injection. Any future optional pack that uses SDK `Context` must define and test a separate context bridge.

### Dependency footprint

One clean CI resolution on 2026-12-04 installed 29 distributions for `mcp==1.30.0` and 28 for `mcp==2.3.0`. The v1 SDK wheel was 234 kB; v2 was 368 kB plus a separate 69 kB `mcp-types` wheel. V2 replaces dependencies such as `httpx`, `httpcore`, `httpx-sse`, `pydantic-settings`, `python-dotenv` and `certifi` with `httpx2`, `httpcore2`, `mcp-types`, `opentelemetry-api` and `truststore`. This is not a meaningful dependency-count or package-size reduction. These are point-in-time resolver results, not a hash-locked comparison; measure installed footprint after candidate locking.

### Decision and acceptance gate

Keep the current production baseline at MCP SDK 1.30.0. The CI-only [synthetic probe](https://github.com/Joka-kun/mcp-lab/blob/feat/lean-runtime-migration/scripts/probe_mcp_sdk_v2.py) passed on CI #259. It covers sync/async dispatch, original-tool argument validation, no direct-call bypass, grouped `CallToolResult` passthrough, modern discovery over stdio and Streamable HTTP, the bare control-plane probe followed by legacy initialize/notifications/tools-list on the same stdio stream, and HTTP Host security.

This remains a compatibility POC, not runtime qualification. It does not import the real 38 registrars or prove structured-output parity, per-tool semantics or the complete 41/42-tool catalogue. MCP SDK context injection is not used by the selected 51-file source runtime; a read-only scan found only project-specific `SupercedeContext`/`EngineContext` types. Before migration:

1. Admit the exact 56-file runtime snapshot and compare the complete 41/42-tool catalogue digest and representative behavior across all 38 modules.
2. Verify structured outputs and error semantics against real runtime tools. Context propagation is outside the current source parity contract; add a separate bridge test only if an optional capability pack introduces MCP SDK `Context`.
3. Generate a hash-locked SDK v2 candidate input; compare transitive dependency footprint, startup, memory and latency against v1.
4. Approve a separate runtime migration, compatibility and rollback plan.

No SDK version change is approved by this review. A newer SDK release or a passing synthetic echo test alone is not evidence of runtime compatibility.
