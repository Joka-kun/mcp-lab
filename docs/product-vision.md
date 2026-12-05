# MCP Lab — Product Vision

## Product

MCP Lab is a self-hosted AI developer and infrastructure platform. It gives supported AI clients a coherent, controlled way to understand software projects, manage engineering workflows and operate explicitly authorized infrastructure.

MCP Lab owns product integration: setup, configuration, access boundaries, diagnostics, component lifecycle, audit and recovery. It does not reimplement upstream domain logic.

MCP Lab is a standalone replacement platform, not a plugin or child service of an installed Home Lab. Its own installer, runtime, project/workspace registry, state, policy, component manager and recovery path are authoritative. It must bootstrap and operate when no other home-lab control plane exists. Existing Home Lab services, APIs, project registries and AI-dev integrations are explicitly outside the product dependency graph.

## Two first-class domains

### Developer Ecosystem

| Upstream | Responsibility | Native integration |
|---|---|---|
| Local work items (planned) | Tasks and dependencies in managed projects | Local provider by default; optional GitHub Issues provider |
| OpenSpec | Requirements, proposals, design, validation and archive | Standalone CLI and agent workflows |
| Codebase Memory | Repository structure, symbols, relationships, impact and index coverage | Native CLI and MCP server |
| Superpowers | Agent engineering methodology, TDD, debugging and review | Agent plugin/skills |

The [development workflow](architecture.md#12-development-workflow) starts from a local workspace and can verify a patch. The planned extensions support broader orchestration and optional GitHub task tracking, PRs and CI. Beads remains a pinned compatibility candidate for disposable qualification.

### Infrastructure

The infrastructure profile grows from safe read-only capabilities: host diagnostics, SSH, Docker inventory, scoped files/projects, network checks and hardware/LLM diagnostics. Mutating operations require a separate least-privilege boundary and explicit confirmation.

## What MCP Lab owns

- One canonical MCP Core and first-party tool contracts.
- Profiles and component installation/configuration/diagnostics/update/rollback.
- Workspace selection and permission enforcement.
- Tunnel/local-agent connectivity and product-level audit.
- Backup, restore and recovery orchestration.

## What upstream tools own

- The roadmap and OpenSpec track development of the MCP Lab repository itself. A project managed by the product chooses its own task provider.
- OpenSpec owns specification artifacts and change lifecycle.
- Codebase Memory owns its index and graph.
- Superpowers owns its skills and agent methodology.
- Git owns source history; GitHub owns remote collaboration and CI.

## Product constraints

- One operator and project-local installation by default; no multi-tenant claims.
- No generic MCP gateway, service mesh, task database, specification engine, code graph or agent framework.
- No unrestricted shell, root Core, raw Docker socket or automatic registration of historical projects.
- No component is marked qualified based only on binary presence or a manifest entry.
