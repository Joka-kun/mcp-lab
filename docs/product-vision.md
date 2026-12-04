# MCP Lab — Product Vision

**Status:** greenfield product definition, implementation in progress  
**Date:** 2026-12-04

## Mission

Build one self-hosted platform through which AI assistants and autonomous coding agents can securely understand software projects, coordinate engineering work, implement and verify changes, and operate authorized infrastructure.

MCP Lab is not a conventional MCP server refactor and is not a migration of the old Home Lab runtime. The old implementation is reference material only. The product is defined by current requirements and verified upstream capabilities.

## Two equal product domains

### AI Infrastructure Platform

- Linux computers and servers, including remote hosts.
- Docker and Compose environments.
- SSH, VPN and network diagnostics.
- Scoped project and filesystem operations.
- Storage, backups and artifact transfer.
- Hardware inventory, GPU and accelerator diagnostics.
- Local LLM and AI-compute connectivity.
- Read-only diagnostics by default; controlled mutations only through explicit authorization.

### AI Developer Platform

- Persistent tasks, dependencies, blockers and readiness.
- Specification-driven changes and acceptance criteria.
- Repository indexing, symbols, dependencies, call graphs and test discovery.
- Agent engineering skills and repeatable TDD/debugging/review workflows.
- Git and GitHub collaboration.
- Tests, security checks, CI evidence and performance baselines.
- Isolated worktrees and safe multi-agent collaboration.

These domains share one installation, configuration, authorization, diagnostics and component-lifecycle model.

## Mandatory Developer Ecosystem

The Developer profile must install, configure, diagnose, update, back up, restore and verify all four components:

1. **Beads** is the only authoritative task/dependency store.
2. **OpenSpec** is the authoritative requirements and change/specification workflow.
3. **Codebase Memory** is the authoritative structural code index.
4. **Superpowers** is the agent-side engineering methodology and skill layer.

Their native functionality remains upstream-owned. MCP Lab supplies the integration, policy, lifecycle and evidence contracts. It must not create another task database, specification engine, code graph or agent methodology.

## Ownership boundaries

| Concern | Authoritative owner |
|---|---|
| Engineering tasks and dependencies | Beads |
| Requirements, proposals, specifications and change archive | OpenSpec |
| Derived repository graph and structural code intelligence | Codebase Memory |
| Agent engineering methodology | Superpowers |
| Source history and working trees | Git |
| Collaboration and CI | GitHub |
| Secure tool access, capability policy, lifecycle and integration evidence | MCP Lab |

`ROADMAP.md` is the product-level milestone and verified-state summary. It is not a replacement for Beads task tracking.

## Product principles

1. **Adopt before building.** Prefer maintained upstream projects and official SDKs. Write only the smallest integration layer that is missing.
2. **One canonical MCP Core.** Keep the Core small, stable and responsible for protocol, authorization, validation, deadlines, errors, audit and readiness.
3. **One owner per kind of state.** Never mirror Beads, OpenSpec or Codebase Memory state into a competing MCP Lab database.
4. **Least privilege by default.** No unrestricted shell, root execution, raw Docker socket or broad filesystem access in the default Core.
5. **Read-only first.** Mutations require capability authorization and explicit confirmation where impact warrants it.
6. **Evidence before completion.** Tests, security checks, commit identity, CI and index freshness must support completion claims.
7. **Independent component lifecycle.** Pin and upgrade each upstream component independently; provide backup, restore and rollback.
8. **Measure performance.** Record repeatable startup, memory, CPU, latency, indexing and concurrency baselines before claiming improvements.
9. **No legacy migration obligation.** Reuse only independently verified algorithms, deployment patterns and security lessons.

## Primary user journey

1. Install MCP Lab and select the supported profile.
2. Configure project scope, secrets, remote hosts and permitted capabilities.
3. Connect ChatGPT through the official tunnel-client or connect a local MCP agent through STDIO.
4. Discover a project and inspect its verified Codebase Memory index.
5. Claim a Beads task, create or update an OpenSpec change, and follow Superpowers workflows.
6. Implement in an isolated Git working tree.
7. Run tests, security checks and CI; record exact evidence.
8. Refresh and verify the code index, archive the OpenSpec change and close the Beads task.
9. Maintain components independently with diagnostics, backups and rollback.

## Non-goals

- Recreating Beads, OpenSpec, Codebase Memory or Superpowers.
- Preserving the legacy registrar catalogue or its tool count.
- A generic unrestricted shell or remote-execution gateway.
- Premature microservices, Kubernetes, Redis, message brokers or a second MCP gateway.
- Running Superpowers as a daemon.
- Treating planned features, source inspection or executable presence as proof of completion.

## Acceptance

The product is correct only when clean-room installation, MCP protocol tests, real Developer Ecosystem workflows, scoped infrastructure operations, security tests, upgrade/rollback, backup/restore and reproducible performance measurements pass independently. See [ROADMAP.md](../ROADMAP.md) and the OpenSpec change for the implementation gates.
