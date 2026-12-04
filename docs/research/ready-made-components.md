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
| [Docker MCP Gateway](https://github.com/docker/mcp-gateway) | Containerized MCP server execution, catalog/discovery, secrets and OAuth integrations, gateway transports and observability. | Could isolate or manage optional upstream MCP servers if MCP Lab later aggregates several backends. | Do not add to the v1 path: it is another gateway and would duplicate the selected direct tunnel-client binding unless it replaces a proven missing capability. |
| [ToolHive](https://github.com/stacklok/toolhive) | Per-server container isolation, lifecycle, registry, proxy/middleware and policy; local and Kubernetes deployment modes. | Candidate for isolating a backend that needs a separate security boundary, especially if multiple upstream MCP servers become necessary. | Keep as a future isolation candidate. First qualify whether the current Compose boundaries are sufficient. |
| [IBM ContextForge](https://github.com/IBM/mcp-context-forge) | Full MCP gateway/registry, admin UI, authentication, server catalog and operational features. | Reference for multi-user registry, governance and audit design. | Too broad for a single-operator v1. Its full deployment brings additional services such as PostgreSQL and Redis; do not adopt without a measured multi-user requirement. |
| [agentgateway](https://github.com/agentgateway/agentgateway) | MCP/A2A/LLM proxy, federation, OAuth, policy, rate limiting, TLS and telemetry. | Possible future edge proxy if MCP Lab later needs federation, multiple upstream gateways or advanced traffic policy. | Not a v1 dependency. |
| [MCPHub](https://github.com/samanhappy/mcphub) | Self-hosted multi-server routing, groups, scoped credentials, UI and logs. | UX reference for multi-server and per-client management. | Research only; require a separate release, license, dependency and security-advisory review before reconsidering. |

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

The canonical Home Lab dependency input is currently exact-version pinned but has no `--hash` entries. The MCP Lab migration selector copies it unchanged as `requirements.lock`, while both candidate and final runtime image targets use pip hash-checking. This is a deterministic build blocker, not a reason to weaken `--require-hashes`.

Use **pip-tools as a build-only lock generator**:

- Keep a small human-maintained `requirements.in` containing application dependencies and exact approved constraints.
- Separate installer/tooling pins from application runtime dependencies. The current input includes `pip==24.0`; retain it only if the image build-toolchain contract explicitly requires that installer version, not merely as an application dependency.
- Run a separately pinned and hash-verified `pip-tools` toolchain with `pip-compile --generate-hashes` to produce a standard pip requirements lock.
- Keep the lock generator out of the product runtime image. Record its exact version and artifact digest with the generated lock.
- Qualify the generated lock under the target Python version and on every supported architecture; verify that platform markers and wheel availability do not produce an untested environment.
- Keep `pip install --require-hashes` in both candidate and final runtime image targets. Candidate qualification also runs `pip check`.

This reuses the established pip requirements format rather than introducing a second runtime package manager or a custom lock parser.

Upstream references:
- pip-tools hash generation: https://pip-tools.readthedocs.io/en/stable/#using-hashes
- pip hash-checking mode and all-requirements/all-dependencies rules: https://pip.pypa.io/en/stable/topics/secure-installs/
