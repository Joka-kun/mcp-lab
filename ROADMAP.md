# MCP Lab — ROADMAP

**Updated:** 2026-12-05  
**Product direction:** Standalone self-hosted AI developer + infrastructure platform  
**Canonical task tracker:** Beads (MCP Lab workspace bootstrap pending)  
**Latest verified implementation commit:** 59e882790f7edf4ef99f67bb34c989debc7ef6a12cf103330dbc62cbb22622fb  
**Current working branch:** perf/artifact-inventory-hot-path-20261205  
**Stacked reviews:** PR #93 — registered-workspace OpenSpec lifecycle; PR #100 — exact Scout coverage-response contract; PR #98 — artifact inventory/evidence hot-path optimization. Hosted verification pending.

This is a milestone/status view, not a duplicate task tracker. Beads will own task dependencies after MCP Lab bootstraps its own verified local workspace.

## Product ownership boundary

MCP Lab is the standalone replacement control plane. The installed Home Lab is not a source of truth and is not a bootstrap or runtime dependency. MCP Lab owns its own installer, CLI, runtime, workspace metadata, configuration/state, developer-tool lifecycle, access policy, health, audit, backup and recovery. No Home Lab AI-dev service, registry, API, connector or daemon may be called by the product. Migration from an existing installation is optional and explicitly user-directed.

## Verified baseline

- The greenfield branch starts from main and is independent of the legacy migration branch.
- The MCP Core uses the official MCP Python SDK 2.3.0 and is tested in-process and over real STDIO.
- The installed mcp-lab CLI provides status, component inventory/install, Developer bootstrap and STDIO server startup.
- The project-local artifact installer verifies exact pinned release byte sizes and SHA-256 digests, rejects untrusted redirects and unsafe archive members, and copies only allowlisted executables into project-local state.
- The canonical component manifest is packaged into the Python wheel; the installed CLI can run without a source checkout.
- The current MCP tools are lab_status, developer_components, workspace_list, workspace_register, codebase_search and codebase_trace; the CLI provides explicit workspace add/list operations.
- OpenSpec 2.3.0 is pinned to the official standalone Linux x64 release asset. CI verifies the official SHA-256 and strictly validates the active change.
- Beads 1.3.4 is pinned to the official Linux amd64 release asset. CI verifies its SHA-256 and tests task/dependency lifecycle and Dolt backup/restore in disposable scratch workspaces.
- Beads, OpenSpec and Codebase Memory 0.12.1 have partial CI qualification, not full product qualification. Superpowers 7.0.2 remains pending.
- The OpenAI tunnel-client 0.0.22 remains a candidate; no existing production tunnel or mini-PC service has been changed.
- No Home Lab runtime, API, project registry, connector or daemon is imported or called by the MCP Lab runtime.

## Latest verification findings

- Pull-request CI run 47448720104 and secret-scan run 47448719953 passed on workspace-registry commit 317c854e67f259d022ca94ba6fc1f8aa423a3da59b9390dab2306430f89f7c70.
- All 68 unit, CLI, workspace-state, artifact-safety, Codebase Memory and MCP integration tests passed in 1.019s.
- Separate bootstrap-hardening PR #24 passed CI run 47448754347 and secret scan 47448754316; all 56 tests passed in 1.019s, including redirect and archive-expansion rejection.
- Performance baseline PR #28 passed CI run 47448600295 and secret scan 47448600286; 55 tests passed, and the benchmark recorded CLI status 729.7 ms median and MCP lab_status 8.0 ms median on the hosted runner.
- Lazy-import optimization PR #29 implementation commit 118a78e2210fc5667047afebe5ae91b00d88b75fd9a368a8f40416b15b4d4a4f passed CI run 47449312407 and secret scan 47449312556; all 56 tests passed in 1.401s. Benchmark medians: CLI status 86.0 ms (-88.2%) and components list 489.1 ms (-56.7%) versus PR #28. Documentation-only follow-up d608e2c90989836cf716231571a35ad81cbc4fa488724362002ddceb765a1985 is awaiting CI.
- OpenSpec 2.3.0 official standalone artifact checksum/version verification and strict greenfield-platform validation passed.
- Beads 1.3.4 official amd64 artifact digest/version verification and isolated task/dependency/ready-work/Dolt backup/restore lifecycle passed.
- The Beads fixture disabled anonymous telemetry and verified that an existing AGENTS.md is not overwritten.
- Codebase Memory 0.12.1 official Linux amd64 artifact digest, byte size and executable version were verified. CI matched the checkout HEAD to GITHUB_SHA before the synchronous fast index, verified a clean checkout afterward, checked metadata_match coverage, graph search, inbound trace_path and the restricted scout MCP STDIO profile.
- Codebase Memory 0.12.1 reports live Git context in verbose index_status; it does not persist the Git SHA that produced the published graph. MCP Lab's CLI records an atomic exact-revision receipt and requires a registered workspace ID for indexing/status; arbitrary paths and roots replaced by symlinks are rejected.
- The installer tests cover wrong digests, untrusted redirects, archive traversal, symlinked state, idempotence, binary receipt integrity and supported Linux architecture mapping.
- Canonical Beads workspace initialization, ARM64 execution and canonical local task workflow remain pending. OpenSpec's full archive lifecycle remains pending. Codebase Memory signed-checksum verification, ARM64 and incremental reindex/rebuild/recovery remain pending; the MCP Lab-owned exact-revision receipt, CLI stale-evidence gate and Core-level read-only Scout graph adapter are implemented. Superpowers skill discovery remains pending.
- No uv.lock is committed yet; a hash-locked transitive Python dependency set remains an explicit packaging task.


## Current engineering cycle

- PR #69 is the canonical shared bounded process runner. It centralizes argv/environment/timeout/output validation, concurrent pipe draining and process-group cleanup without a daemon or new runtime dependency.
- PR #93 is the selected OpenSpec child of PR #69. It requires registered workspace IDs, reuses `state.resolve_workspace`, returns shared `ProcessResult` directly and compares directory identities before and after binary resolution.
- OpenSpec exposes only fixed list/show/strict-validate and explicitly confirmed archive operations. The CI smoke registers a disposable workspace and archives only its copy; the six-tool MCP smoke also rejects unknown workspace IDs.
- PR #100 ports the exact Scout coverage-response contract onto the current PR #93 head, so Codebase Memory and OpenSpec share one registered-workspace resolver and process runner. Stale PR #71 is superseded.
- PR #98 ports the useful artifact-import, cached-manifest-validation and centralized component-evidence changes from #66/#67/#84 onto the current PR #93/#96 stack; the older branches are superseded. PR #72 defers server domain adapters until tool invocation; PR #79 handles generated-file ignores; PR #80 tracks reproducible Python dependency locking.
- Path-based OpenSpec variants and alternate runner branches are superseded; do not merge PR #73/#75/#77/#81/#82/#83/#87/#88/#91 alongside PR #93. PR #71 is superseded by rebased PR #100.
- Current hosted CI/Secret Scan remain blocked by runner provisioning failures (`runner_id=0`, zero steps and no logs). Do not infer a test pass from an unassigned job.

## Implemented

- [x] Define the two product domains and mandatory Developer Ecosystem.
- [x] Keep Beads, OpenSpec, Codebase Memory and Superpowers as independent upstream authorities.
- [x] Use one canonical MCP Core and native adapters; reject a generic gateway by default.
- [x] Separate the clean product branch from the migration branch.
- [x] Implement the official SDK-based MCP Core with status, component inventory and explicit workspace list/register tools.
- [x] Pin candidate upstream artifacts and record Linux amd64/arm64 SHA-256 values where applicable.
- [x] Add manifest validation that prevents unverified components from being marked active.
- [x] Add in-process and real STDIO initialize/list/call tests.
- [x] Restore blocking full-history and working-tree secret scans with exact reviewed commit-ID false-positive exceptions.
- [x] Reduce per-call manifest-copy overhead without exposing the cached mutable object.
- [x] Add OpenSpec 2.3.0 strict CI validation and Beads 1.3.4 scratch lifecycle/backup/restore checks.
- [x] Add Codebase Memory 0.12.1 amd64 exact-checkout fast-index and read-only scout MCP STDIO smoke tests.
- [x] Record ADR 0011 for the Codebase Memory scout-only agent profile.
- [x] Record ADR 0012 for Codebase Memory index freshness evidence.
- [x] Record ADR 0013 for standalone control-plane ownership and no Home Lab dependency.
- [x] Add the local mcp-lab CLI and package the canonical component manifest in the wheel.
- [x] Add the MCP Lab-owned SQLite workspace registry with explicit CLI/MCP registration, owner-only state and concurrency/path tests (ADR 0014).
- [x] Add checksum-verified project-local installation of pinned Beads, OpenSpec and Codebase Memory binaries with safe archive handling and binary integrity receipts.

## Parallel review branches

- PR #23 — workspace registry and managed Codebase Memory lifecycle: CI and secret scan pass on commit 317c854; 68 tests pass.
- PR #24 — bootstrap hardening: CI and secret scan pass, 56 tests pass.
- PR #25 — canonical MCP STDIO smoke after bootstrap: CI and secret scan pass.
- PR #26 — AST architecture-boundary guard: CI and secret scan pass.
- PR #27 — cached manifest hot-path optimization: CI and secret scan pass.
- PR #28 — performance baseline: benchmark harness and CI smoke run pass; 55 tests pass, no latency thresholds asserted.
- PR #29 — lazy MCP server imports: implementation CI and secret scan pass, 56 tests; CLI status improves 88.2% and components list 56.7%; documentation-only follow-up CI is pending.
- PR #31 — reduce Git snapshot process overhead: CI run 47452815575 and secret scan 47452815160 pass after preserving registered-workspace and bounded-process guardrails; combines Git root and HEAD into one process.
- PR #32 — pass project identity to the Codebase Memory scout smoke: CI and secret scan pass.
- PR #33 — install pinned Superpowers through Codex Marketplace: CI and secret scan pass; real supported-harness skill discovery remains pending.
- PR #34 — require managed Codebase Memory operations to use registered workspaces: CI and secret scan pass.
- PR #35 — pass project identity to the Codebase Memory scout verifier: CI and secret scan pass.
- PR #36 — harden Codebase Memory receipt/state metadata and Git snapshot execution: CI run 47454022501 and secret scan 47454022428 pass; adds descriptor-based no-follow checks, strict schema/permission validation and bounded reads; stacked on PR #31.
- PR #41 — Core-level freshness-gated Codebase Memory Scout gateway: CI run 47455884520 and secret scan 47455884458 pass; search is restricted to receipt-verified paths and trace is navigation-only.
- PR #44 — batch exact Codebase Memory coverage checks for index and graph freshness; up to 128 paths are checked in one native process; CI pending.
- PR #69 — selected shared bounded process runner, including graceful process-group shutdown.
- PR #93 — registered-workspace OpenSpec lifecycle adapter; 17 focused adapter scenarios, 18 workspace-registry tests and 11 process-runner scenarios passed in isolated local harnesses; full-suite and hosted CI/Secret Scan pending.
- PR #100 — exact Scout coverage-response contract; rejects duplicate requests, malformed/duplicate/unrequested/missing/mismatched rows, wrong totals and paginated responses. Four isolated contract tests passed, including nine malformed-response variants; full Codebase Memory suite and hosted CI/Secret Scan pending.
- PR #98 — defer installer-only imports, remove redundant cached-manifest validation and centralize validated component install evidence for Codebase Memory. Regression tests added; full artifact/Codebase suites and hosted CI/Secret Scan pending.
- PR #88 — superseded by PR #93.

## P0 — Reliable CI and security signal

- [x] Keep full-history and working-tree secret scans blocking.
- [x] Re-run push and pull-request CI and secret scanning after verified baseline changes.
- [x] Validate the active OpenSpec change with the pinned standalone CLI in strict mode.
- [x] Keep CI green after CLI and workspace-registry changes on the verified baseline.
- [ ] Obtain completed exact-head CI and Secret Scan runs for PR #93, PR #100 and PR #98; recent runs have not produced completed test steps/logs, so no hosted verification is claimed.

## P1 — Self-contained bootstrap and reproducible runtime

- [ ] Generate a hash-locked transitive Python dependency lock for supported platforms.
- [ ] Implement a minimal self-hosted runtime and Docker Compose packaging; do not import the old Home Lab runtime or its service topology.
- [ ] Execute the project-local bootstrap, initialize the canonical Beads workspace and qualify the installed Beads/OpenSpec/Codebase Memory binaries; signed-checksum verification and ARM64 qualification remain open.
- [ ] Install Superpowers 7.0.2 through the supported agent skills path and verify discovery.
- [x] Implement the MCP Lab-owned workspace registry with explicit registration/listing and owner-only embedded SQLite state.
- [ ] Implement profiles and product configuration.
- [ ] Qualify the official tunnel-client in a separate project-local profile without changing any existing production tunnel.
- [ ] Prove clean-host installation and recovery with no Home Lab installed or reachable.

## P2 — Bootstrap native Developer Ecosystem

- [ ] Initialize the project-owned Beads workspace and create real task/dependency records.
- [x] Verify Beads 1.3.4 amd64 artifact and isolated create/dependency/ready/claim/close plus Dolt backup/restore workflow in CI.
- [ ] Verify Beads ARM64 execution and canonical local embedded-Dolt workflow.
- [x] Verify OpenSpec 2.3.0 release digest and strict validation of this change in CI.
- [ ] Exercise OpenSpec create/validate/archive lifecycle in an isolated project copy.
- [x] Verify Codebase Memory 0.12.1 amd64 artifact digest/version, exact workflow Git SHA, clean synchronous indexing, metadata_match, graph search, inbound trace and restricted scout MCP profile in CI.
- [x] Implement the MCP Lab-owned atomic Codebase Memory index receipt and fail-closed CLI freshness status for explicit registered workspaces.
- [x] Harden receipt reads/writes, lock files and state directories with no-follow descriptors, strict owner/mode checks, complete schema validation and bounded short-read handling (PR #36; CI and secret scan pass).
- [ ] Verify signed checksum and ARM64; implement incremental reindex/rebuild/recovery.
- [x] Enforce the freshness gate on every agent-facing graph call through the Core-level Scout adapter; search is restricted to exact verified paths and trace is navigation-only.
- [x] Batch exact coverage checks for indexing and graph freshness into one bounded native call (PR #44; up to 128 paths).
- [x] Resolve registered workspace identity once per graph request and reuse it across freshness validation and execution; remove redundant registry reads and canonical-path resolution.
- [x] Defer Codebase Memory adapter imports until explicit index or graph operations; ordinary CLI status and MCP server initialization no longer import it.
- [x] Reuse validated coverage paths and one subprocess environment across graph freshness and execution; avoid duplicate filesystem checks and environment copies.
- [ ] Install Superpowers 7.0.2 through the supported agent skills path and verify discovery.
- [ ] Exercise one end-to-end engineering change using all four Developer Ecosystem components.

## P3 — Bounded native adapters and lifecycle

- [ ] Add allowlisted Beads operations using fixed argv, explicit cwd, environment allowlists, deadlines, output caps and cancellation.
- [x] Port the bounded OpenSpec lifecycle adapter onto the current optimized CLI base using registered workspace IDs and the shared process runner (PR #93; focused local adapter/process harnesses pass; hosted verification pending).
- [x] Require exact non-paginated Scout coverage responses with one-to-one requested/returned paths and fail-closed regression tests (PR #100; hosted verification pending).
- [x] Defer installer-only imports, validate cached manifests once and reuse centralized component install evidence across artifact and Codebase Memory paths (PR #98; hosted verification pending).
- [x] Add checksum-pinned, versioned candidate binary installation with safe archive handling and project-local integrity receipts; installation does not activate or qualify components.
- [ ] Add signed-checksum verification, doctor/update/backup/restore/rollback and explicit side-by-side activation.
- [x] Store an atomic Codebase Memory index receipt, require registered workspace IDs, reject symlink-replaced roots and bound Codebase Memory subprocess output.
- [x] Enforce graph freshness at the Core boundary through bounded read-only Scout tools; no automatic reindex or upstream maintenance tools are exposed to agents.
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
- [x] Add repeatable CLI/MCP latency benchmark harness and record before/after lazy-import measurements.
- [ ] Measure peak RSS, idle CPU, indexing time and concurrent-agent throughput on a controlled reference host.
- [ ] Independent security and architecture review.

## Cleanup policy

- Keep only files with an active implementation, test, CI, product, architecture, security or operational purpose.
- Do not delete useful ADRs, upstream provenance, acceptance criteria or roadmap history merely to reduce file count.
- Keep generated state, caches, downloaded binaries, credentials and model artifacts outside Git.
- Remove obsolete files only after checking all source, test, workflow and documentation references.

## Update policy

After every project-changing request/session, update the exact branch baseline, CI evidence, actual component qualification state, blockers and next actions. Never mark planned or partially checked work complete.
