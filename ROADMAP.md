# MCP Lab — ROADMAP

**Last updated:** 2026-12-05  
**Product direction:** Greenfield self-hosted AI infrastructure + developer platform  
**Canonical status:** this root file is the only current roadmap; the duplicate `docs/roadmap.md` has been removed from the working tree and remains recoverable from Git history.

## Current verified state

- 2026-12-05: CI #463 (`47431214550`) and Secret scan #810 (`47431214579`) passed on commit `573d89c`. Evidence: 177 unit tests, 16 SDK 1.30.0 compatibility stdio tests, 6 SDK 2.3.0 Core contract tests, SDK v2 protocol probe, universal hash-lock regeneration, Linux amd64/arm64 wheel checks, and real STDIO verification inside the built runtime image (exactly two tools). Runtime image: 68,579,566 bytes. Dependency input: one direct pin and 30 hash-locked transitive packages. The image is 597,375 bytes smaller than the preceding SDK 2 build with inherited direct pins. No production cutover.
- 2026-12-05: PR #2 head `5311a01` CI #484 (`47433425129`) failed before unit tests in `validate_manifests.py`: the validator still required a Gitleaks binary version/checksum in Dockerfile after the migration/maintenance build stage had been removed. Secret scan #829 (`47433425091`) passed. The failure did not reach unit, SDK, Docker or Compose verification. This cycle removes the stale binary manifest/build contract and the remaining migration/candidate CI and test artifacts; fresh CI is pending.
- 2026-12-05: CI #541 (`47440604492`) on cleanup follow-up `c08a53e` passed manifest, OpenSpec, lock/wheel, unit, SDK 1.30.0 stdio, SDK 2.3.0 transport, compile and Compose contract gates. The runtime image built, but its final image-contract assertion failed because a synthetic CI probe file was included in the image through a broad Docker build-context allowlist; the prior assertion reported only a boolean, not the leaked path. Secret scan #893 (`47440604679`) passed. This follow-up uses an exact-file Docker allowlist and prints any leaked probe paths; fresh CI is pending.
- 2026-12-05: CI #547 (`47441682058`) and Secret scan #899 (`47441682162`) passed on commit `312193b7a8143631a9a1cfbb725b0f1d4b38deffa755fbbadfffbf715aef72af`. Evidence: 118 unit tests run (115 passed, 3 skipped), 16 SDK 1.30.0 STDIO tests, 6 SDK 2.3.0 transport tests, manifest/Developer Ecosystem/OpenSpec validation, universal lock and amd64/arm64 wheel checks, Docker launcher and Compose contract, runtime image build/smoke test, and actual Compose mount/credential-isolation check. Runtime image: 68,579,461 bytes; Docker build context: 87.65 KB; all 14 image-contract checks passed and `build_probe_paths` was empty.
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
- [x] Qualify the Core dependency lock and real runtime-image STDIO path; CI #463 and Secret scan #810 passed on commit `573d89c`.

No production host, tunnel, router, Home Lab service or user credential was changed in this session.

- 2026-12-05: The native Home Lab toolchain reports Beads 1.3.4, Codebase Memory 0.12.1, OpenSpec 2.3.0 and Superpowers 7.0.2 installed/qualified globally, but its project registry contains 36 projects and no MCP Lab entry. Exact project resolution for “MCP Lab” returns `HOLD_PROJECT_RESOLUTION`. Per `AGENTS.md`, Beads task operations and Codebase Memory impact/index queries for this repository are blocked until the operator enrolls the exact Git checkout. Do not substitute a second task database or custom indexer.


## P0 — Establish the greenfield foundation

- [x] Consolidate roadmap ownership: root ROADMAP.md is canonical; remove the duplicate 32 KB docs/roadmap.md from the active tree. The historical snapshot remains in Git history.

- [x] Run CI for the new manifest validator and OpenSpec change; CI #433 and Secret scan #784 passed.
- [x] Audit and retire the migration/candidate pipeline as one coherent change. The active launcher, CLI, Dockerfile and Compose already no longer expose it; this cycle removes the residual migration/candidate scripts, dedicated tests, obsolete CI image/candidate targets and Gitleaks binary build metadata. Keep the generic MCP discovery verifier, checksum-pinned artifact fetcher, runtime lock generation and separate pinned Gitleaks GitHub Action.
- [x] Remove the obsolete migration/candidate CLI and container paths.
- [ ] Implement profile-based product lifecycle commands and guided installation.
- [x] Regenerate the universal hash lock for MCP SDK 2.3.0 from one direct dependency; verify amd64/arm64 wheel downloads.
- [x] Commit the generated lock and pass CI's byte-for-byte comparison.
- [x] Pass the Core's real STDIO discovery test inside the built runtime image.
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

- The active launcher, CLI, Dockerfile and Compose no longer expose migration commands, migrator/stager services or candidate/migration image targets. This cycle retires the remaining standalone migration/candidate scripts, their dedicated tests and stale CI build contracts. Historical migration documentation remains non-normative.
- `scripts/verify_runtime.py` backs generic MCP server selection and read-only verification; keep it. `scripts/fetch_pinned_artifact.py` remains required for the official tunnel-client download.
- scripts/fetch_pinned_artifact.py is still required by the tunnel-client image build and must remain.
- runtime/requirements.lock is now a universal SHA-256 lock for MCP SDK 2.3.0, generated from one direct dependency. Its 30-package transitive closure is verified in CI for Linux amd64/arm64; `production_active` remains SDK 1.30.0 until a separately approved cutover.
- Draft PR #21 (feat/greenfield-product) is stacked on PR #2 and repeats architecture, manifest and OpenSpec work already present in PR #2. Continue from PR #2's current head; do not merge the duplicate stack without reconciliation.

## Next concrete action

The cleaned PR head is now qualified by CI #547 and Secret scan #899. The next gate is to enroll the exact `Joka-kun/mcp-lab` checkout as a stable project in the native Home Lab AI-dev registry. Current project resolution returns `HOLD_PROJECT_RESOLUTION`, and no local checkout was found on the registered mini-PC/desktop roots; Beads task operations and Codebase Memory indexing must remain blocked until the exact checkout is enrolled. Do not substitute a custom task database or source index. After native task, revision-bound index and Superpowers workflow receipts exist, implement and qualify the Developer profile and its four upstream workflows.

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
