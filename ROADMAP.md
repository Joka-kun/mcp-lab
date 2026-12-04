# MCP Lab — ROADMAP

**Last updated:** 2026-12-04  
**Product direction:** Greenfield self-hosted AI infrastructure + developer platform  
**Canonical status:** this file is the current roadmap; docs/roadmap.md is retained as historical engineering-session evidence.

## Current verified state

- 2026-12-04: CI #433 (`47426538710`) and Secret scan #784 (`47426538661`) passed on commit `5b75479`: 176 unit tests, Developer Ecosystem manifest validation, OpenSpec v2.3.0 standalone validation, 16 real MCP SDK 1.30.0 stdio tests, isolated SDK 2.3.0 compatibility probe, dependency-lock regeneration, Docker builds and Compose credential/mount isolation. The SDK 2.3.0 result is a synthetic compatibility probe, not yet the new product Core.

- [x] Reassessed the repository and product mission from first principles.
- [x] Selected a modular-monolith architecture with one canonical MCP Core.
- [x] Defined the AI Infrastructure and AI Developer Platform as equal product domains.
- [x] Made Beads, OpenSpec, Codebase Memory and Superpowers mandatory Developer profile components.
- [x] Reviewed upstream releases, installation methods and LICENSE files.
- [x] Pinned exact Linux amd64/arm64 artifact hashes and Superpowers source commit in versions/developer-ecosystem.lock.json.
- [x] Added an OpenSpec change record and architecture decisions for the greenfield product.
- [x] Added a validator and unit tests for the mandatory component manifest.
- [x] Run the new manifest and OpenSpec checks in GitHub CI; CI #433 and Secret scan #784 passed.
- [ ] Install and qualify the Developer profile using real upstream binaries.
- [ ] Implement and run the new MCP Core.

No production host, tunnel, router, Home Lab service or user credential was changed in this session.

## P0 — Establish the greenfield foundation

- [x] Run CI for the new manifest validator and OpenSpec change; CI #433 and Secret scan #784 passed.
- [ ] Audit current migration-specific files and references; remove only files proven unused by the new product.
- [ ] Replace migration-first install/CLI commands with profile-based product lifecycle.
- [ ] Rebuild the dependency lock for the official MCP Python SDK v2.3.0.
- [ ] Implement the canonical MCP Core with STDIO and qualified loopback Streamable HTTP.

## P1 — Mandatory Developer profile

- [ ] Install Beads 1.3.4 and test task/dependency/ready/claim/close workflows.
- [ ] Install OpenSpec 2.3.0 and test change creation, validation and archival.
- [ ] Install Codebase Memory 0.12.1 and test indexing, graph queries, coverage and Git-revision freshness.
- [ ] Integrate Superpowers 7.0.2 through native agent plugin mechanisms.
- [ ] Implement bounded native CLI adapters and component diagnostics.
- [ ] Complete one end-to-end MCP Lab change using all four components.
- [ ] Add independent update, backup, restore and rollback tests.

## P1 — Security and infrastructure

- [ ] Implement default-deny capability authorization and audit records.
- [ ] Implement safe project/file/Git operations with path and symlink protections.
- [ ] Design and qualify the optional narrow host helper.
- [ ] Add read-only host and Docker diagnostics.
- [ ] Add SSH/network diagnostics with strict host-key verification.
- [ ] Add explicit confirmation for destructive operations.

## P2 — Product operations

- [ ] Guided installation for Core/Developer/Infrastructure/Full profiles.
- [ ] Readiness, diagnostics and health reporting.
- [ ] Independent component update and rollback.
- [ ] Backup and restore of configuration, secrets references, Beads and OpenSpec state.
- [ ] Clean-room Linux installation and reproducible CI.

## P2 — Performance and concurrency

- [ ] Establish Core startup/RSS/CPU/MCP latency baselines.
- [ ] Measure Developer profile download and image sizes.
- [ ] Measure Codebase Memory indexing time and memory on representative repositories.
- [ ] Test parallel Beads claims and Git worktree isolation.
- [ ] Verify stale-index detection and concurrent source-change rejection.

## Release gates

Nothing is release-complete until it has actual evidence for:
- clean installation and reproducible build;
- MCP protocol and client connectivity;
- all four native Developer Ecosystem workflows;
- one complete end-to-end engineering change;
- security/negative tests;
- backup/restore/update/rollback;
- performance baselines;
- independent review of the security model.

Planned work remains unchecked until verified.
