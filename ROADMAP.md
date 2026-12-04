# MCP Lab Roadmap

**Last updated:** 2026-12-04  
**Active work branch:** `feat/greenfield-platform`  
**Product stage:** greenfield architecture and integration qualification

## Product direction

Build a self-hosted AI infrastructure and developer platform around one small MCP Core. The two equal domains are infrastructure operations and AI-assisted software development.

The mandatory Developer profile contains Beads, OpenSpec, Codebase Memory and Superpowers. They remain the native owners of tasks, specs, code intelligence and agent methodology.

## Current verified state

- The repository contains a Docker-first operator/deployment scaffold, project-local configuration/secrets, official tunnel-client wiring and non-root container boundaries.
- The inherited CI baseline on parent commit `3b08ca3` passed CI #427 and Secret scan #778. This is evidence for the inherited scaffold only, not for changes on the new greenfield branch.
- An isolated public-API MCP Python SDK v2.3.0 probe passed grouped dispatch, schema validation, STDIO discovery/initialize and Streamable HTTP Host-policy checks on the inherited branch.
- Official upstream release versions, Linux amd64/arm64 artifact hashes and MIT licenses have been recorded for Beads 1.3.4, OpenSpec 2.3.0 and Codebase Memory 0.12.1. Superpowers 7.0.2 is pinned to an exact upstream commit.
- The greenfield architecture, ADR 0008, Developer Ecosystem contract and OpenSpec change are being established in this branch.
- Previous migration-specific documentation is preserved under `docs/archive/` as historical evidence.

## Not yet implemented or qualified

- Canonical MCP Core and its real tool registry.
- Production Developer profile installation and lifecycle commands.
- MCP Lab's own persistent Beads store and dependency-linked roadmap tasks.
- OpenSpec strict validation in CI.
- Codebase Memory index of MCP Lab with exact-revision receipt and representative queries.
- Superpowers installation/discovery through each supported agent's native plugin mechanism.
- Infrastructure capability adapters and their authorization boundaries.
- Clean-room install, independent component upgrade, backup/restore, rollback and performance baselines.

No production host, tunnel, router, service or credential has been changed.

## Priorities

### P0 — Make the Developer Ecosystem real

1. Add checksum-pinned CI qualification for all four upstream components.
2. Run Beads create/dependency/ready/claim/close/doctor tests.
3. Initialize the actual MCP Lab Beads store and create dependency-linked roadmap tasks.
4. Initialize OpenSpec and validate all active changes with `openspec validate --all --strict`.
5. Index MCP Lab itself with Codebase Memory at the exact commit and verify known symbols.
6. Add the Codebase Memory revision receipt and stale-query gate.
7. Document and test Superpowers discovery/installation for supported agents.

### P1 — Implement the canonical MCP Core

1. Use official MCP Python SDK v2.3.0 public APIs.
2. Implement one registry, typed capability contracts, per-capability authorization, readiness, structured errors, deadlines and audit.
3. Keep STDIO as the primary transport; qualify authenticated Streamable HTTP separately.
4. Replace migration-specific runtime verification with actual MCP Core contract tests.

### P2 — Add safe infrastructure capabilities

1. Host and hardware read-only diagnostics.
2. Scoped files and Git operations.
3. SSH enrollment, host-key verification and command allowlists.
4. Docker read-only operations through a restricted boundary.
5. Explicitly confirmed mutating operations only where independently justified.

### P3 — Product lifecycle

1. Unified install/profile/config/doctor/status commands.
2. Independent version pinning and updates for each upstream component.
3. Native backup/restore and per-component rollback.
4. Reproducible multi-architecture builds and clean-room installation.

### P4 — Independent acceptance and simplification

1. End-to-end developer workflow using MCP Lab itself.
2. Security and concurrency tests.
3. Performance baselines for startup, memory, CPU, MCP latency and indexing.
4. Remove migration-only code only after checking imports, build inputs, tests, docs, operator workflows and rollback references.
5. Obtain independent architecture/security review.

## Architectural rules

- Beads owns tasks; OpenSpec owns specs/changes; Codebase Memory owns the code graph; Superpowers owns agent skills.
- Git is source history; GitHub/CI is collaboration and verification.
- No parallel task/spec/code-index systems.
- No generic unrestricted shell, root Core or raw Docker socket.
- No new microservice, database, broker or gateway without measured need.
- Never mark planned work complete.
- Never claim performance improvement without repeatable benchmark evidence.
- Keep this roadmap as product-level milestones and verified state; task-level work belongs in Beads.

## Next concrete actions

1. Commit the greenfield architecture, ADR, OpenSpec proposal/specs and upstream version pins.
2. Add CI qualification for Beads, OpenSpec, Codebase Memory and Superpowers.
3. Initialize the persistent Beads task store for this repository.
4. Implement the smallest MCP Core vertical slice with tests before expanding capabilities.
