# MCP Lab — Target Architecture

**Status:** Proposed Greenfield architecture, 2026-12-04.  
**Supersedes:** The legacy-runtime migration direction in ADR 0005.  
**Decision record:** [ADR 0008](adr/0008-greenfield-platform-architecture.md).

## 1. Current-state assessment

The current PR #2 branch is an infrastructure and source-admission scaffold, not the target product.

Verified repository facts:

- The repository contains 59 tracked files.
- runtime/server.py does not exist. runtime/ contains a placeholder README and a requirements lock prepared for the legacy import.
- The current Compose topology has CLI, tunnel, agent, migrator and stager jobs. The migrator and stager exist for legacy source admission.
- The host launcher is 366 lines and includes project scoping, state setup, tunnel collision checks and migration/candidate dispatch.
- The current Dockerfile contains runtime, maintenance, migration and candidate build paths.
- The current CI proves configuration, filesystem safety, image construction, lock generation, migration tooling and protocol probes. It does not prove a working Greenfield MCP server or the four Developer Ecosystem integrations.
- The current product vision still describes Developer Workflow as optional and preserves 38 registrars plus the 41/42-tool catalogue. Those are inconsistent with the newly agreed product direction.

The existing security work is useful. The migration workflow is not a product requirement.

## 2. Architectural objective

Build the smallest self-hosted platform that:

1. Provides a stable MCP entry point for MCP Lab-owned capabilities.
2. Manages upstream Developer Ecosystem components without rewriting them.
3. Provides safe, scoped infrastructure capabilities.
4. Connects ChatGPT and local agents using standard MCP transports.
5. Installs, diagnoses, updates and recovers components reproducibly.

Do not create a general-purpose gateway, agent framework, database service or plugin framework unless an acceptance-tested requirement proves it necessary.

## 3. Target topology

~~~text
                  AI CLIENTS
       ChatGPT / Codex / local MCP agents
                  |          |
        OpenAI tunnel     stdio / SSH stdio
        tunnel-client          |
                  |             |
                  +------ MCP endpoints ------+
                         |                     |
                 MCP Lab Core           Native upstream MCP
                 first-party tools      Codebase Memory
                         |              beads-mcp (when needed)
                         |
              MCP Lab Control Plane
           CLI / config / health / lifecycle
                         |
                Capability runtimes
              /          |           \
          Developer   Infrastructure   Connectors
          Beads       SSH / hosts       GitHub
          OpenSpec    Docker            other MCP
          Codebase    files / network   servers
          Memory
          Superpowers skills are installed
          into supported agent environments,
          not run as a server.
~~~

The diagram describes logical boundaries. Do not turn each box into a separate network service by default.

## 4. Core and control plane

### MCP Lab Core

Use the official MCP SDK with public APIs. The current repository's SDK v2.3.0 probe is synthetic; it is not runtime qualification. A Greenfield server can target the current stable SDK v2 line, but the exact release must be pinned and tested before adoption.

The Core should contain only MCP Lab-owned tools and product-specific adapters:

- Capability and installation status.
- Explicit workspace selection.
- Scoped project/file operations where justified.
- Safe first-party infrastructure diagnostics.
- Capability health and readiness.
- Narrow adapters for upstream operations when a client genuinely requires one endpoint.

Tool registration should have one executable source of truth: the actual MCP server implementation. A capability manifest may describe version, prerequisites, permissions and lifecycle, but must not become a second executable tool registry.

### Control plane

The control plane is a small CLI and configuration layer. It manages:

- Install and setup.
- Profile and capability selection.
- Doctor and status.
- Tunnel and agent configuration.
- Component versions and health.
- Update, backup, restore and rollback.

Do not build a web dashboard for v1. Do not make the host launcher a second application. The host wrapper should do only what must run outside Docker: resolve this checkout, scope Compose and pass validated arguments. Product logic belongs in the container.

## 5. Developer Ecosystem integration model

The four mandatory components are different kinds of software. Treating all of them as MCP daemons would be an architectural mistake.

### Beads

Use the native bd CLI and its project-local data as the default for shell-enabled coding agents. The upstream project recommends CLI plus hooks in shell-capable environments because it has lower context overhead than exposing the full MCP schema.

Use the upstream beads-mcp server for MCP-only environments where direct CLI execution is unavailable or unsuitable. Do not reimplement the task graph.

Beads uses embedded Dolt by default for single-writer use. Add Dolt server mode only when measured concurrent writers require it.

### OpenSpec

Use the native OpenSpec CLI and its agent skills. OpenSpec is a specification workflow and file-based project artifact, not a background server.

Pin its CLI version and Node runtime in the Developer profile. Use the upstream init, update, validate and archive commands. Do not build a second spec engine.

### Codebase Memory

Use the upstream native binary, CLI and MCP server. Keep its graph/index store under its own configured data root. Do not copy its graph into a new MCP Lab database or implement a second code indexer.

Prefer verified upstream release artifacts over building the native project from source as part of every MCP Lab install.

### Superpowers

Install the upstream agent plugin/skills for supported agent harnesses. It is not a daemon and does not need an MCP server.

Use the official Codex plugin installation path where Codex is the selected agent. MCP Lab may provide setup checks and version guidance, but must not claim native Superpowers execution in a client that does not support its plugin/skill mechanism.

## 6. MCP exposure and tunnel topology

The official OpenAI tunnel-client remains the only component responsible for OpenAI tunnel authentication, polling and response delivery. Do not reimplement its queue or transport protocol.

The current tunnel-client documentation describes a required main channel and additional channel-qualified MCP bindings. It also documents a single active tunnel-client instance per tunnel ID for stdio, a 120-second hosted request deadline and a 10 MiB serialized request/response limit.

Architecture decision:

1. Keep one tunnel-client process per configured tunnel ID.
2. Test the exact pinned tunnel-client release and ChatGPT connector behavior for multiple channels before relying on channel routing.
3. Local coding agents may connect directly to native MCP servers over stdio; remote agents may use SSH stdio.
4. Prefer direct upstream MCP endpoints where the client can address them.
5. If ChatGPT cannot select the required channels and one connector is a hard product requirement, add only a narrow, explicit MCP Lab composition adapter for selected upstream tools. Do not create a generic arbitrary MCP proxy.

Long-running indexing, builds and deployments must not be synchronous tunnel calls if they can exceed the hosted deadline. Use native asynchronous operation support or a bounded job/status/result pattern. Do not introduce Redis or a general queue solely for this.

## 7. Infrastructure execution boundary

The current container security posture deliberately has no host network, privileged mode, Docker socket or host-home mount. That is a good default, but it means the current container cannot truthfully claim full host or Docker administration.

Use a staged model:

- First: read-only diagnostics and remote operations through explicitly configured SSH targets.
- Next: Docker inventory through a narrowly filtered, read-only API boundary or a remote Docker context over SSH.
- Later: mutating Docker/host operations only through named, allowlisted operations with explicit confirmation and a separate privilege boundary.
- Optional host helper only if a real local-host use case cannot be served safely through SSH or an existing native component.

Never mount the raw Docker socket into the MCP Core. Never expose unrestricted shell, sudo or arbitrary script execution.

## 8. State ownership

Do not create a central MCP Lab database for data already owned by upstream tools.

| State | Authoritative owner |
|---|---|
| Tasks and dependencies | Beads / Dolt |
| Specifications and change artifacts | OpenSpec files in the project |
| Code graph and index | Codebase Memory / its SQLite store |
| Agent methodology | Superpowers plugin/skills |
| Source history | Git |
| Remote collaboration | GitHub |
| MCP Lab configuration and lifecycle metadata | Small project-local config/state files |
| Secrets | Project-local secret files or supported secret references |

Each workspace must be explicitly selected and scoped. Do not automatically register or import every historical project.

## 9. Deployment

Keep Docker Compose as the initial self-hosted deployment mechanism.

Use profiles for Core, Developer and Infrastructure capabilities. Split processes or containers only when an upstream component, dependency runtime, state store or privilege boundary justifies the separation.

Remove the migration-only maintenance image and source-admission pipeline from the distributable product once the new Greenfield runtime is implemented and independently tested.

Do not add Kubernetes, Redis, Postgres, a service mesh, a generic orchestrator or a web UI to v1.

## 10. Security model

- Single-operator self-hosted deployment by default; no multi-tenant claims.
- Read-only operations by default.
- Explicit project/workspace allowlists.
- Separate tunnel credentials from server/provider credentials.
- No secrets in tool output, logs, images or command-line literals.
- No raw Docker socket in Core.
- No unrestricted shell or root helper.
- Mutations use prepare/confirm/apply semantics with a bounded operation scope.
- Enforce authorization in the actual tool invocation path, not in disconnected policy code.
- Record operation outcome and evidence without storing unnecessary sensitive payloads.

## 11. Performance and reliability

Measure the actual product, not the migration scripts or image size alone.

Required baselines:

- Clean startup and MCP initialization.
- Resident memory and idle CPU.
- MCP tool latency.
- Native upstream startup and call overhead.
- Codebase indexing time and index freshness.
- Concurrent agent behavior.
- Tunnel timeout behavior.
- Update, restart and rollback behavior.

The previous 153-to-58 file-read reduction is a static migration-analysis optimization. It is not evidence of faster MCP requests or a faster product.

## 12. Legacy material

The following are historical migration evidence, not Greenfield acceptance criteria:

- 38 legacy registrar modules.
- 41/42 legacy tool catalogue.
- 55/56 source/deployment parity.
- The old Home Lab Compose adapter and source selector.
- The legacy runtime dependency freeze.
- Migration candidate manifests and promotion workflow.

Retain this evidence in Git history or clearly labelled legacy documentation. Do not import old tools or register old projects automatically. Reuse an old capability only after it passes the new product requirement, security and upstream-adoption review.

## 13. Architecture acceptance

The architecture is not complete until tests demonstrate:

1. Clean installation on a supported Linux host.
2. A real MCP server starts and passes initialize/tools/list.
3. ChatGPT tunnel and local stdio clients can invoke real tools.
4. Beads, OpenSpec, Codebase Memory and Superpowers each perform a real supported workflow.
5. MCP Lab itself is developed using the integrated Developer Ecosystem.
6. Workspace boundaries and read/write permissions are enforced.
7. Infrastructure operations work only through their declared boundary.
8. Components update and roll back independently.
9. Backup and restore preserve each upstream's native state.
10. Performance and security baselines are reproducible.
