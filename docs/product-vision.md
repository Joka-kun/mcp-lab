# MCP Lab — Product Vision

## Product

MCP Lab is a self-hosted AI developer and infrastructure platform. It gives supported AI clients a coherent, controlled way to understand software projects, manage engineering workflows and operate explicitly authorized infrastructure.

MCP Lab owns product integration: setup, configuration, access boundaries, diagnostics, component lifecycle, audit and recovery. It does not reimplement upstream domain logic.

MCP Lab is a standalone replacement platform, not a plugin or child service of an installed Home Lab. Its own installer, runtime, project/workspace registry, state, policy, component manager and recovery path are authoritative. It must bootstrap and operate when no other home-lab control plane exists. Existing Home Lab services, APIs, project registries and AI-dev integrations are explicitly outside the product dependency graph.

## Two first-class domains

### Developer Ecosystem

| Upstream | Responsibility | Native integration |
|---|---|---|
| Beads | Tasks, stable IDs, dependencies and readiness in local projects | Native CLI; repository seed plus project-local task data |
| OpenSpec | Requirements, proposals, design, validation and archive | Standalone CLI and agent workflows |
| Codebase Memory | Repository structure, symbols, relationships, impact and index coverage | Native CLI and MCP server |
| Superpowers | Agent engineering methodology, TDD, debugging and review | Agent plugin/skills |

The [development workflow](architecture.md#12-development-workflow) starts from a local workspace and can verify a patch. Beads owns task state, while MCP Lab's SQLite journal owns execution state. GitHub is an optional remote for repository collaboration, PRs and CI; task ownership does not depend on GitHub Issues.

### Infrastructure

The infrastructure profile grows from safe read-only capabilities: host diagnostics, SSH, Docker inventory, scoped files/projects, network checks and hardware/LLM diagnostics. Mutating operations require a separate least-privilege boundary and explicit confirmation.

## What MCP Lab owns

- One canonical MCP Core and first-party tool contracts.
- Profiles and component installation/configuration/diagnostics/update/rollback.
- Workspace selection and permission enforcement.
- Tunnel/local-agent connectivity and product-level audit.
- Backup, restore and recovery orchestration.

## What upstream tools own

- Beads owns engineering tasks and dependencies. The repository ships a seed backlog; each checkout keeps its live task state locally.
- A managed project chooses one task provider. SQLite records MCP Lab execution state, not duplicate tasks.
- OpenSpec owns specification artifacts and change lifecycle.
- Codebase Memory owns its index and graph.
- Superpowers owns its skills and agent methodology.
- Git owns source history; GitHub owns remote collaboration and CI.

## Product constraints

- One operator and project-local installation by default; no multi-tenant claims.
- No generic MCP gateway, service mesh, task database, specification engine, code graph or agent framework.
- No unrestricted shell, root Core, raw Docker socket or automatic registration of historical projects.
- No component is marked qualified based only on binary presence or a manifest entry.
