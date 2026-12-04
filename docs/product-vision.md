# MCP Lab — Product Vision

## Mission

Build a modular, self-hosted AI infrastructure and developer platform through which AI assistants and autonomous coding agents can securely understand, develop and operate software projects and infrastructure.

MCP Lab is a product, not a refactor of a legacy MCP server. The goal is a reproducible installation that an operator can deploy in their own project directory, configure with their own credentials and maintain without depending on the original developer's machines, addresses or private infrastructure.

## Two equal product domains

### AI Infrastructure

- Linux computers and servers.
- Docker containers and application environments.
- Network, VPN, router and connectivity diagnostics.
- Remote hosts and SSH.
- Files, storage and project workspaces.
- Hardware, GPUs and local AI compute.
- Diagnostics, monitoring, controlled operations and recovery.

### AI Developer Platform

- Tasks, dependencies, blockers and readiness.
- Specification-driven development and architectural change history.
- Codebase indexing, structural search, call/dependency graphs and change impact.
- Agent skills and repeatable engineering methodology.
- Git and GitHub collaboration.
- Tests, security checks, CI and acceptance evidence.
- Project lifecycle and safe multi-agent coordination.

Neither domain is an optional side project. Both use the same installation, configuration, authorization, diagnostics and component-lifecycle model.

## Mandatory upstream foundations

MCP Lab adopts and integrates the native upstream implementations:

1. **Beads** is the sole task/dependency engine.
2. **OpenSpec** is the sole specification and change-management engine.
3. **Codebase Memory** is the code-structure/indexing engine.
4. **Superpowers** is the supported agent methodology and skills layer.

Their ownership is deliberately non-overlapping. MCP Lab must not create another task database, competing specification engine, parallel code graph or replacement skills framework.

The four projects are mandatory in the official Developer profile. They may have separate versions and processes, but they must be installed, configured, diagnosed, updated, backed up and verified through MCP Lab's product lifecycle.

## User experience

An operator should be able to:

1. Clone MCP Lab into a chosen project folder.
2. Run a guided preflight that explains prerequisites and required permissions.
3. Select Core, Developer and Infrastructure capabilities.
4. Configure their own ChatGPT tunnel credentials if ChatGPT connectivity is wanted; local stdio use remains possible without a tunnel.
5. Install pinned component versions with verified artifacts.
6. Run a real doctor/readiness check for each selected capability.
7. Connect ChatGPT through the official OpenAI tunnel-client and local agents through MCP stdio.
8. Upgrade or roll back one component without forcing unrelated upgrades.
9. Back up and restore project configuration and component-owned state.
10. Verify the installation using protocol, integration, security and end-to-end tests.

This is the target journey, not a claim that the current repository already implements it.

## Profiles

| Profile | Purpose | Product contract |
|---|---|---|
| Core | Canonical MCP server, protocol, configuration, authorization, audit and tunnel integration | Small, stable and always available |
| Developer | Beads, OpenSpec, Codebase Memory and Superpowers | Mandatory first-class profile; upstream functionality remains native |
| Infrastructure | Host, Docker, SSH, network, files, storage and compute capabilities | Narrowly scoped operations with explicit privilege boundaries |

Profiles are deployment and capability selections, not separate products. Developer components can run as native processes or agent-side skills; they do not need to become permanent microservices.

## Architecture principles

- Start with a modular monolith and one canonical MCP Core.
- Adopt mature upstream tools before writing custom functionality.
- Keep adapters thin and use native CLIs/APIs.
- Do not add a generic gateway, database, broker, service mesh or admin UI without a demonstrated requirement.
- Separate privileged host operations from the unprivileged Core.
- Keep state project-local by default and secrets separate.
- Make component versions independently pin-able and independently reversible.
- Use read-only defaults, explicit approvals, bounded execution and audit records.
- Measure performance; do not infer improvements from code-size changes.
- Keep documentation and ROADMAP synchronized with actual implementation.

## Engineering lifecycle

1. Beads records the task, dependencies and blockers.
2. OpenSpec defines the requirement, change and acceptance criteria.
3. Codebase Memory investigates the exact repository revision and relevant code/tests.
4. Superpowers guides investigation, design, TDD, implementation, debugging and review.
5. Git records the source changes.
6. CI executes deterministic verification.
7. MCP Lab records capability and acceptance evidence.
8. OpenSpec archives the completed change.
9. Beads closes the task with the actual commit and verification evidence.
10. ROADMAP records the verified milestone and remaining work.

The workflow must not allow a task to be marked complete merely because files changed or a process exited successfully.

## Explicit non-goals

- No mandatory migration of legacy registrars, tool catalogues or runtime snapshots.
- No preservation of owner-specific IP addresses, hostnames, credentials or paths.
- No replacement implementation of Beads, OpenSpec, Codebase Memory or Superpowers.
- No unrestricted shell, root access or unrestricted Docker socket exposed through MCP Core.
- No premature microservice architecture.
- No duplicate task, specification, code-index or agent-methodology systems.

## Acceptance

The product is complete only when clean-room installation, real MCP client interoperability, all four Developer components, safe infrastructure operations, independent component updates, backup/restore, rollback, CI, security checks and performance baselines have objective evidence. The detailed gates live in [ROADMAP.md](../ROADMAP.md) and the active OpenSpec change.
