# MCP Lab — ROADMAP

**Updated:** 2026-12-05  
**Product direction:** Greenfield self-hosted AI developer + infrastructure platform  
**Canonical task tracker:** Beads (not yet initialized for this repository)  
**Latest verified implementation commit:** 1faf81aa2a0467fe76abc7e5f5971ca4c900c6cc601f9081ed6d2184fde7cdd2  
**Current working branch:** feat/greenfield-core  
**Draft PR:** #22 — Greenfield MCP Lab: clean Core foundation and upstream manifest

This is the persistent milestone/status roadmap. Individual tasks and dependencies belong in Beads once the repository has a real Beads workspace; this file is not a parallel task tracker.

## Product ownership boundary

MCP Lab is the standalone replacement control plane. The installed Home Lab is not a source of truth and is not a bootstrap or runtime dependency. MCP Lab owns its own installer, workspace metadata, configuration/state, developer-tool lifecycle, access policy, health, audit and recovery. No Home Lab AI-dev service, registry, API, connector or daemon may be called by the product. Migration from an existing installation is optional and explicitly user-directed.

## Verified baseline

- The greenfield branch starts from main and is independent of the legacy migration branch.
- The current product tree is deliberately small: one MCP Core package, a small project-local artifact installer/CLI, one candidate component manifest, focused tests, CI and product/architecture docs.
- The only implemented MCP tools are lab_status and developer_components.
- The official MCP Python SDK 2.3.0 passes in-process and real STDIO protocol tests.
- OpenSpec 2.3.0 is pinned to the official standalone Linux x64 release asset. CI verifies the official SHA-256 and strictly validates the active change.
- Beads 1.3.4 is pinned to the official Linux amd64 release asset. CI verifies its SHA-256 and tests task/dependency lifecycle and Dolt backup/restore in disposable scratch workspaces.
- Beads, OpenSpec and Codebase Memory 0.12.1 have partial CI qualification, not full product qualification. Superpowers 7.0.2 remains pending.
- The OpenAI tunnel-client 0.0.22 remains a candidate; no existing production tunnel or mini-PC service has been changed.

## Latest verification findings

- Push CI run 47442708881 and pull-request CI run 47442715145 passed all workflow steps on commit `1faf81aa2a0467fe76abc7e5f5971ca4c900c6cc601f9081ed6d2184fde7cdd2`.
- Push secret-scan run 47442708921 and pull-request secret-scan run 47442715247 passed blocking full-history and working-tree Gitleaks scans on the same revision.
- All 31 unit, CLI, artifact-safety and MCP integration tests passed.
- OpenSpec 2.3.0 official standalone artifact checksum/version verification and strict greenfield-platform validation passed.
- Beads 1.3.4 official amd64 artifact digest/version verification and isolated task/dependency/ready-work/Dolt backup/restore lifecycle passed.
- The Beads fixture disabled anonymous telemetry and verified that an existing AGENTS.md is not overwritten.
- The CI bootstrap now installs all three executable upstream candidates through MCP Lab itself; a follow-up real MCP STDIO smoke test verifies three installed binaries and one agent-side Superpowers integration.
- Codebase Memory 0.12.1 official Linux amd64 artifact digest, byte size and executable version were verified.
- Codebase Memory CI matched git rev-parse HEAD to GITHUB_SHA before the synchronous fast index and confirmed the same HEAD plus a clean working tree afterward.
- Verbose index_status confirmed the canonical project root and matching live Git head. check_index_coverage returned metadata_match for src/mcp_lab/components.py; graph search found component_summaries; inbound trace_path returned its indexed call path.
- The native Codebase Memory STDIO server passed the restricted scout profile test. index_repository, delete_project, manage_adr and ingest_traces were not exposed. Status, coverage, graph search and trace calls succeeded over MCP.
- Codebase Memory cache/runtime state stayed outside Git; watcher_enabled, auto_watch and auto_index were disabled in the disposable test environment.
- Upstream limitation: Codebase Memory 0.12.1 reports live Git context in verbose index_status; it does not persist the Git SHA that produced the published graph. Exact-revision CI indexing is verified, but production stale-index protection requires an MCP Lab-owned receipt and gate.
- The component-summary hot path reads the cached manifest without deep-copying the entire manifest on each MCP tool call, while returning fresh dictionaries to callers.
- The manifest validator rejects boolean schema versions, malformed component IDs and boolean artifact sizes. Partial qualification requires evidence and open checks; qualified status requires evidence and zero remaining checks.
- Canonical Beads workspace initialization, ARM64 execution and canonical remote sync remain pending. OpenSpec's full archive lifecycle remains pending. Codebase Memory signed-checksum verification, ARM64, persistent freshness receipt/stale-index rejection, rebuild/recovery and managed lifecycle remain pending. Superpowers skill discovery remains pending.
- No uv.lock is committed yet; a hash-locked transitive Python dependency set remains an explicit packaging task.

## Implemented

- [x] Define the two product domains and mandatory Developer Ecosystem.
- [x] Keep Beads, OpenSpec, Codebase Memory and Superpowers as independent upstream authorities.
- [x] Use one canonical MCP Core and native adapters; reject a generic gateway by default.
- [x] Separate the clean product branch from the migration branch.
- [x] Implement the official SDK-based MCP Core with two read-only status tools.
- [x] Pin candidate upstream artifacts and record Linux amd64/arm64 SHA-256 values where applicable.
- [x] Add manifest validation that prevents unverified components from being marked active.
- [x] Add in-process and real STDIO initialize/list/call tests.
- [x] Keep the current implementation small; remove unused migration-era service/package scaffolding from this branch.
- [x] Restore blocking full-history and working-tree secret scans with two exact, reviewed commit-ID false-positive exceptions.
- [x] Reduce per-call manifest-copy overhead without exposing the cached mutable object.
- [x] Reject boolean schema versions and require evidence for partial and fully qualified states; a qualified component must have no remaining native checks.
- [x] Validate component identifiers before building manifest indexes and reject boolean artifact sizes.
- [x] Correct stale contributor instructions to match the current project layout.
- [x] Add OpenSpec 2.3.0 config and strict CI validation using the verified standalone release artifact.
- [x] Add Beads 1.3.4 amd64 scratch workflow with dependency gating, backup/restore and AGENTS.md preservation.
- [x] Add Codebase Memory 0.12.1 amd64 exact-checkout fast-index, metadata freshness, graph search, inbound trace and read-only scout MCP STDIO smoke tests with isolated cache/runtime.
- [x] Record ADR 0011: only expose Codebase Memory's scout profile to agents; keep indexing/maintenance outside the agent-facing tool surface.
- [x] Record ADR 0012: use an MCP Lab-owned index receipt because upstream v0.12.1 does not persist the graph's indexed Git SHA.
- [x] Record ADR 0013: MCP Lab owns its self-hosted control plane; installed Home Lab services and registries are not dependencies.
- [x] Add the project-local candidate artifact installer and CLI bootstrap for Beads, OpenSpec and Codebase Memory with exact archive-size/SHA-256 checks, safe single-binary extraction, versioned receipts and idempotent installs.
- [x] Add artifact-installer tests for wrong digests, untrusted redirects, archive traversal, symlinked state, idempotence and supported Linux architecture mapping.

## P0 — Reliable CI and security signal

- [x] Verify the setup-python action pin on fresh workflow runs.
- [x] Attribute both historical Gitleaks findings to SHA-256 Git commit IDs.
- [x] Keep the current working-tree scan clean.
- [x] Add only the two exact fingerprints to the ignore file and keep full-history scanning blocking.
- [x] Re-run push and pull-request CI and secret scanning after the changes.
- [x] Verify the active OpenSpec change with the pinned standalone CLI in strict mode.

## P1 — Self-contained bootstrap and reproducible runtime

- [ ] Generate a hash-locked transitive Python dependency lock for supported platforms.
- [ ] Implement a minimal self-hosted installer/runtime and Docker Compose packaging; do not import the old Home Lab runtime or its service topology.
- [ ] Execute the project-local bootstrap, initialize the canonical Beads workspace and qualify the installed Beads/OpenSpec/Codebase Memory binaries; signed-checksum verification and ARM64 qualification remain open.
- [ ] Install Superpowers 7.0.2 through the supported agent skills path and verify discovery.
- [ ] Add an MCP Lab-owned workspace registry/configuration and profile lifecycle.
- [ ] Qualify the official tunnel-client in a separate project-local profile without changing any existing production tunnel.
- [ ] Prove clean-host installation and recovery with no Home Lab installed or reachable.

## P2 — Bootstrap native Developer Ecosystem

- [ ] Initialize the project-owned Beads workspace and create real task/dependency records.
- [x] Verify Beads 1.3.4 amd64 artifact and isolated create/dependency/ready/claim/close plus Dolt backup/restore workflow in CI.
- [ ] Verify Beads ARM64 execution and canonical project remote push/pull.
- [x] Verify OpenSpec 2.3.0 release digest and strict validation of this change in CI.
- [ ] Exercise OpenSpec create/validate/archive lifecycle in an isolated project copy.
- [x] Verify Codebase Memory 0.12.1 amd64 artifact digest/version, exact workflow Git SHA, clean synchronous indexing, metadata_match, graph search, inbound trace and restricted scout MCP profile in CI.
- [ ] Verify Codebase Memory signed checksum and ARM64; implement the MCP Lab-owned index receipt and reject graph evidence when current Git SHA/tree differs; test source-change invalidation, rebuild and recovery.
- [ ] Install Superpowers 7.0.2 through the supported agent skills path and verify discovery.
- [ ] Exercise one end-to-end engineering change using all four components.

## P3 — Bounded native adapters and lifecycle

- [ ] Add allowlisted Beads, OpenSpec and Codebase Memory operations using fixed argv, explicit cwd, environment allowlists, deadlines, output caps and cancellation.
- [x] Add checksum-pinned, versioned candidate binary installation with safe archive handling and project-local receipts; installation does not activate or qualify components.
- [ ] Add signed-checksum verification, doctor/update/backup/restore/rollback and explicit side-by-side activation.
- [ ] Store an atomic Codebase Memory index receipt (canonical root, indexed Git SHA, clean-tree state, binary version and index time); gate graph answers on it. Do not treat v0.12.1's live index_status.git.head_sha as a persisted indexed revision.
- [ ] Keep Superpowers installation agent-side; do not create a daemon.

## P4 — ChatGPT and local-agent access

- [ ] Qualify tunnel-client 0.0.22 in an isolated profile.
- [ ] Verify ChatGPT connector behavior and multi-channel routing.
- [ ] Keep one active tunnel-client process per tunnel ID for stdio bindings.
- [ ] Verify local stdio and remote SSH stdio independently.
- [ ] Do not change any existing production tunnel.

## P5 — Infrastructure profile

- [ ] Add read-only host diagnostics and scoped file/project operations.
- [ ] Add SSH with host-key verification and named remote diagnostics.
- [ ] Add Docker inventory through a restricted read-only boundary; never mount the raw Docker socket into Core.
- [ ] Add privileged mutations only through separately reviewed helpers and explicit confirmation.

## P6 — Independent product acceptance

- [ ] Clean-room amd64 and arm64 installation.
- [ ] Real end-to-end change using all four Developer Ecosystem components.
- [ ] Positive and negative permission/security tests.
- [ ] Backup/restore and component rollback drills.
- [ ] Startup, RSS, idle CPU, MCP latency, indexing time and concurrency baselines.
- [ ] Independent security and architecture review.

## Parallel review branches

- PR #51 — serialize component/version/architecture installs with a private no-follow flock; prevent duplicate downloads and concurrent publish races (stacked on PR #27).

## Cleanup policy

- Keep only files with an active implementation, test, CI, product, architecture, security or operational purpose.
- Do not delete useful ADRs, upstream provenance, acceptance criteria or roadmap history merely to reduce file count.
- Keep generated state, caches, downloaded binaries, credentials and model artifacts outside Git.
- Remove obsolete files only after checking all source, test, workflow and documentation references.

## Update policy

After every project-changing request/session, update the exact branch baseline, CI evidence, actual component qualification state, blockers and next actions. Never mark planned or partially checked work complete.
