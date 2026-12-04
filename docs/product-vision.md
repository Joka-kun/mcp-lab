# MCP Lab — Product Vision

**Status:** Greenfield product direction; architecture proposed 2026-12-04.

## The product

MCP Lab is a self-hosted AI Developer and Infrastructure Platform.

It provides one manageable installation through which supported AI clients can access approved developer tools and infrastructure capabilities. MCP Lab owns the product integration: setup, configuration, lifecycle, access boundaries, diagnostics, version management and recovery.

It does not own or recreate the internal business logic of the upstream systems it integrates.

The product has two first-class areas:

1. Developer Ecosystem.
2. Infrastructure Capabilities.

Neither area is a legacy compatibility layer. Both are part of MCP Lab's intended product.

## Mandatory Developer Ecosystem

The following upstream projects are mandatory product components:

| Component | Responsibility | Native integration type |
|---|---|---|
| Beads | Persistent tasks, dependencies, blockers and ready work | Native CLI; upstream beads-mcp where an MCP-only client needs it |
| OpenSpec | Requirements, proposals, specs, plans, validation and archive | Native CLI and agent skills |
| Codebase Memory | Repository indexing, symbols, dependency graph, impact and code queries | Native MCP server and native CLI |
| Superpowers | Agent engineering methodology, TDD, planning, debugging and review | Agent plugin / skills |

MCP Lab must support installing, configuring, pinning, diagnosing, updating and verifying these components. Their native data stores and responsibilities remain authoritative.

They must also be used to develop MCP Lab itself:

- Beads tracks MCP Lab engineering work.
- OpenSpec describes significant changes.
- Codebase Memory indexes MCP Lab.
- Superpowers guides supported coding agents.

This is dogfooding, not a second implementation of their functionality.

## Infrastructure capabilities

The infrastructure profile should grow from a small, safe baseline:

- Read-only Linux and host diagnostics.
- Remote host access through SSH.
- Docker and Compose inventory and diagnostics.
- Scoped project and file access.
- Network connectivity diagnostics.
- Controlled, explicitly authorized operational actions.

Host administration, router configuration, firewall changes, arbitrary scripts and unrestricted Docker operations are not default capabilities. Add them only behind a separately reviewed boundary and a concrete use case.

## Product profiles

Profiles are installation selections over one product, not separate products:

- Core: MCP endpoint, CLI, configuration, tunnel and lifecycle management.
- Developer: Beads, OpenSpec, Codebase Memory and Superpowers.
- Infrastructure: scoped host, SSH, Docker and network capabilities.
- Full: Core plus Developer and Infrastructure.

The Developer profile is a mandatory supported product area. A minimal Core installation may omit its runtime dependencies, but must not omit the profile, its integration contracts or its tests.

## Primary user journey

1. Install MCP Lab in a project-local directory using Docker Compose.
2. Configure the operator's own credentials and enabled profiles.
3. Run diagnostics and see which capabilities are ready, misconfigured or unavailable.
4. Connect ChatGPT through the official OpenAI tunnel-client, or connect a local agent through MCP stdio.
5. Select an explicitly allowed project workspace.
6. Ask an agent to inspect a codebase, understand the task graph, read or create a specification, implement a change and verify it.
7. Use infrastructure capabilities only within the configured host, project and operation boundaries.
8. Update components independently and recover to a known-good version.

No installation may depend on the developer's private infrastructure, credentials, addresses, project paths or accounts.

## What MCP Lab owns

- Product installation and configuration.
- MCP client connectivity and first-party MCP tools.
- Capability enablement and prerequisites.
- Workspace boundaries and permission enforcement.
- Component version pins, health and update policy.
- Consistent diagnostics, logs and recovery.
- Integration contracts and end-to-end acceptance tests.

## What upstream tools own

- Beads owns task identity, task graph and its database.
- OpenSpec owns specification files and its change lifecycle.
- Codebase Memory owns its index, graph and native query implementation.
- Superpowers owns its skills and agent methodology.
- Git owns source history.
- GitHub owns remote collaboration, PRs and Actions.

MCP Lab must not create a competing task database, specification engine, code graph, agent-skill framework or Git implementation.

## What MCP Lab is not

- A new AI model.
- A general-purpose agent orchestration framework.
- A generic MCP gateway or service mesh.
- A multi-tenant hosted SaaS.
- A replacement for Docker, Git, SSH or the upstream Developer Ecosystem.
- An unrestricted remote shell or root control plane.
- A mandatory migration of every tool or project from the old Home Lab runtime.
