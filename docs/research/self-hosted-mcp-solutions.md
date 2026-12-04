# Review of ready-made self-hosted MCP components

**Reviewed:** 2026-12-04  
**Purpose:** avoid reimplementing mature gateway, runtime and deployment capabilities.

This is an initial architecture review, not a claim that any candidate has been adopted or qualified. Upstream documentation and the actual MCP Lab compatibility/security requirements must be checked again before pinning a dependency.

## Shortlist

| Project | What it provides | Potential value to MCP Lab | Main concern / boundary |
|---|---|---|---|
| [Docker MCP Gateway](https://github.com/docker/mcp-gateway) | Runs MCP servers in containers; catalog, discovery, secrets/OAuth integrations, logs/tracing and gateway transports. Includes Docker Compose examples. | Closest fit for a Docker-first single-server deployment and containerized optional backends. | It is itself a gateway. Do not put it in front of our own gateway unless it demonstrably replaces a required part without duplicating routing/auth/tool policy. |
| [ToolHive](https://github.com/stacklok/toolhive) | MCP server lifecycle, per-server container isolation, proxy/middleware, registry, policy and local/Kubernetes deployment modes. | Strong candidate for isolating optional or privileged backend MCP servers and applying container/network policy. | Broader platform than a single-node friend install may need. Verify CLI/runtime footprint, supported deployment mode and whether Compose integration is simpler than a small native Compose stack. |
| [IBM ContextForge](https://github.com/IBM/mcp-context-forge) | Full MCP gateway/registry, admin UI, server catalog, auth and deployment options. Its Compose quick start includes gateway, PostgreSQL and Redis. | Useful reference for registry, admin, auth, audit and operational capabilities. | Likely too much mandatory infrastructure for the first single-user release. Do not adopt its full stack unless multi-user registry or governance needs justify the operational cost. |
| [agentgateway](https://github.com/agentgateway/agentgateway) | MCP/A2A/LLM proxy, federation, OAuth, policy, rate limiting, TLS and OpenTelemetry. | Possible future edge proxy if MCP Lab needs multiple upstream servers, federation or advanced policy. | Broader than the initial product and risks adding a second control/data plane before there is a measured need. |
| [MCPHub](https://github.com/samanhappy/mcphub) | Self-hosted gateway/control plane with server routing, scoped credentials, groups, UI and logs. | Reference for multi-server and per-client UX. | Requires a separate security-advisory, release and dependency review before any adoption. |

## Initial recommendation

### Adopt now as the deployment foundation

**Docker Engine + Docker Compose v2** should be the first supported deployment substrate. It is already familiar, portable across common self-hosted Linux servers and sufficient for a single-host product. The initial install should remain a small Compose project, not a new orchestrator.

### Evaluate as runtime building blocks

1. **Docker MCP Gateway** — compare its container execution, transport, secret and catalog behavior with what MCP Lab would otherwise need to write. Only adopt if it can host our custom tool service without creating a nested-gateway design or weakening our auth/method contract.
2. **ToolHive** — compare its per-server isolation and policy enforcement for optional backends and host-sensitive operations. Prefer it only if the added isolation is worth the runtime/operational cost.

These are alternatives to evaluate, not components to install together by default.

### Use as design references, not default dependencies

- **ContextForge:** study its deployment, auth, registry and audit design; do not import its PostgreSQL/Redis-heavy full stack for a single-user installation without evidence.
- **agentgateway:** revisit when federation, multiple upstream gateways, A2A or advanced edge policy becomes a real requirement.
- **MCPHub:** review security history and exact release posture before reconsidering.

## Build versus adopt

| Capability | Default approach |
|---|---|
| MCP protocol and SDK implementation | Adopt the official stable MCP SDK after compatibility qualification. |
| Container lifecycle and service composition | Adopt Docker Compose; do not build a container orchestrator. |
| MCP server isolation | Prefer upstream isolation/runtime components if a tested deployment integration is available; otherwise isolate only the specific backend that needs it. |
| MCP Lab tool contracts and registry metadata | Build the thin product-specific contract because it must preserve our tool names, schemas, permissions and compatibility baseline. |
| Authentication/authorization policy | Reuse mature primitives where possible, but retain an explicit MCP Lab capability contract and default-deny behavior. |
| OpenAI ChatGPT connectivity | Use the official tunnel client as an optional connector; each operator supplies their own credentials. |
| Installer and operator CLI | Build a small wrapper around Compose and official prerequisite checks; do not build a general-purpose PaaS UI. |
| Backups, health checks and release verification | Build only the thin workflows specific to MCP Lab's state and deployment model. |
| Databases, caches, service mesh, Kubernetes | Do not make mandatory for v1 without a measured requirement. |

## Evaluation gates

Before adopting any candidate, record:

1. Exact upstream repository, release, license and maintenance activity.
2. Supported CPU architectures and Docker/Podman/Compose deployment options.
3. Actual process and memory footprint on a small VPS/mini-PC.
4. MCP protocol revisions and stdio/Streamable HTTP compatibility.
5. Authentication, authorization, method/tool filtering and secret handling.
6. Whether it preserves MCP Lab's 42-tool full-profile contract and does not duplicate tool definitions.
7. Health checks, logs, metrics, backup/restore and upgrade/rollback behavior.
8. Dependency tree, image provenance, CVEs and secret scanning.
9. Reproducible tests in an isolated environment.
10. Net reduction in code and operational complexity compared with the smallest native implementation.

## Sources

- Docker MCP Gateway README: https://github.com/docker/mcp-gateway
- Docker MCP Gateway Compose example: https://github.com/docker/mcp-gateway/tree/main/examples
- ToolHive README: https://github.com/stacklok/toolhive
- ToolHive architecture overview: https://github.com/stacklok/toolhive/blob/main/docs/arch/00-overview.md
- IBM ContextForge README: https://github.com/IBM/mcp-context-forge
- IBM ContextForge deployment guide: https://github.com/IBM/mcp-context-forge/blob/main/docs/docs/deployment/index.md
- agentgateway README: https://github.com/agentgateway/agentgateway
- MCPHub repository: https://github.com/samanhappy/mcphub
