# MCP Lab — ROADMAP

**Last updated:** 2026-12-05  
**Product direction:** Greenfield self-hosted AI infrastructure + developer platform  
**Canonical status:** this root file is the only current roadmap; the duplicate `docs/roadmap.md` has been removed from the working tree and remains recoverable from Git history.

## Current verified state

- 2026-12-05: Core first slice exists at `runtime/server.py` with two read-only tools. CI #461 (`47431144642`) regenerated the universal 30-package SDK 2.3.0 lock and successfully downloaded hash-verified Linux amd64/arm64 wheels. It stopped only because the committed lock still contained SDK 1.30.0; the generated lock is now being promoted into the repository. No image qualification is claimed until the next CI passes.
- 2026-12-04: CI #434 (`47426885077`) and Secret scan #785 (`47426885167`) passed on commit `5f8aba5`: 176 unit tests, Developer Ecosystem manifest validation, OpenSpec v2.3.0 standalone validation, 16 real MCP SDK 1.30.0 stdio tests, isolated SDK 2.3.0 compatibility probe, dependency-lock regeneration, Docker builds and Compose credential/mount isolation. The SDK 2.3.0 result is a synthetic compatibility probe, not yet the new product Core.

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
- [x] Add the first read-only MCP Core slice with `health` and `capabilities` tools plus SDK v2.3.0 contract/STDIO tests.
- [ ] Qualify the Core dependency lock and real runtime-image STDIO path; the current CI #442 failure is the lock mismatch described below.

No production host, tunnel, router, Home Lab service or user credential was changed in this session.

## P0 — Establish the greenfield foundation

- [x] Consolidate roadmap ownership: root ROADMAP.md is canonical; remove the duplicate 32 KB docs/roadmap.md from the active tree. The historical snapshot remains in Git history.

- [x] Run CI for the new manifest validator and OpenSpec change; CI #433 and Secret scan #784 passed.
- [x] Audit current migration-specific files and references. The migration/candidate pipeline is still coupled across the host launcher, control-plane CLI, Dockerfile stages, Compose services, CI and contract tests; remove it as one coherent change rather than deleting individual scripts. Keep the generic MCP discovery verifier and checksum-pinned artifact fetcher unless their remaining callers are replaced.
- [ ] Replace migration-first install/CLI commands with profile-based product lifecycle.
- [x] Regenerate the universal hash lock for MCP SDK 2.3.0 from one direct dependency; verify amd64/arm64 wheel downloads.
- [ ] Commit the generated lock and pass CI's byte-for-byte comparison.
- [ ] Pass the Core's real STDIO discovery test inside the built runtime image.
- [ ] Extend the canonical MCP Core only after the two-tool first slice is qualified; keep STDIO as the only default transport.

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

## Current repository hygiene findings

- The migration-only implementation is not dead code yet: it remains referenced by the host launcher, Python CLI, Docker build targets, Compose migrator/stager services, CI and dedicated tests. Remove or archive it as a complete dependency slice; partial deletion would break the build and test contract.
- scripts/verify_runtime.py also backs the generic MCP server-set and verify path, so retain or rename and update it rather than deleting it with migration code.
- scripts/fetch_pinned_artifact.py is still required by the tunnel-client image build and must remain.
- runtime/requirements.lock now comes from the greenfield SDK 2.3.0 dependency graph; the CI byte-for-byte comparison and runtime-image STDIO check remain the acceptance gates.
- Draft PR #21 (feat/greenfield-product) is stacked on PR #2 and repeats architecture, manifest and OpenSpec work already present in PR #2. Continue from PR #2's current head; do not merge the duplicate stack without reconciliation.

## Next concrete action

Commit the generated minimal SDK 2.3.0 hash lock, pass the CI byte-for-byte comparison and actual Core STDIO verifier inside the runtime image. Then remove the migration/candidate pipeline as one reviewed change, preserving only generic verification and artifact-download utilities still used by the greenfield product.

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
