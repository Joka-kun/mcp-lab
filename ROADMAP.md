# MCP Lab — ROADMAP

**Updated:** 2026-12-05  
**Product direction:** Standalone self-hosted AI developer + infrastructure platform  
**Canonical task tracker:** Beads (MCP Lab workspace bootstrap pending)  
**Latest verified baseline:** PR #44 (93 tests), PR #49 (93 tests) and PR #53 (92 tests) passed CI and Secret Scan.
**Integration anchor:** `fix/codebase-process-group-cleanup` (PR #56; targeted CI/Secret Scan reruns still produced zero workflow steps).  
**Current working branch:** `feat/openspec-registered-workspace-final-20261205` (PR #95, stacked on PR #92).  
**Parallel work:** PR #29 (CLI lazy imports), #75 (shared bounded process runner), #92 (registered workspace resolver), #95 (OpenSpec lifecycle), #94 (generated-artifact ignore policy), #48 → #57 (installer hardening).  
**Unverified heads:** PRs #55, #56, #57 and #62; latest CI/Secret Scan attempts and targeted job reruns ended before the first workflow step. No tests or secret scanning ran on those exact heads.  
**Draft PR:** #75 — shared bounded native process supervision (stacked on PR #29; current head verification blocked before workflow steps).

This is a milestone/status view, not a duplicate task tracker. Beads will own task dependencies after MCP Lab bootstraps its own verified local workspace.

## Product ownership boundary

MCP Lab is the standalone replacement control plane. The installed Home Lab is not a source of truth and is not a bootstrap or runtime dependency. MCP Lab owns its own installer, CLI, runtime, workspace metadata, configuration/state, developer-tool lifecycle, access policy, health, audit, backup and recovery. No Home Lab AI-dev service, registry, API, connector or daemon may be called by the product. Migration from an existing installation is optional and explicitly user-directed.

## Verified baseline

- The greenfield branch starts from main and is independent of the legacy migration branch.
- The MCP Core uses the official MCP Python SDK 2.3.0 and is tested in-process and over real STDIO.
- The installed mcp-lab CLI provides status, component inventory/install, Developer bootstrap and STDIO server startup.
- The project-local artifact installer verifies exact pinned release byte sizes and SHA-256 digests, rejects untrusted redirects and unsafe archive members, and copies only allowlisted executables into project-local state.
- The canonical component manifest is packaged into the Python wheel; the installed CLI can run without a source checkout.
- The current MCP tools are lab_status, developer_components, workspace_list, workspace_register, codebase_search and codebase_trace; graph calls are read-only and freshness-gated.
- OpenSpec 2.3.0 is pinned to the official standalone Linux x64 release asset. CI verifies the official SHA-256 and strictly validates the active change.
- Beads 1.3.4 is pinned to the official Linux amd64 release asset. CI verifies its SHA-256 and tests task/dependency lifecycle and Dolt backup/restore in disposable scratch workspaces.
- Beads, OpenSpec and Codebase Memory 0.12.1 have partial CI qualification, not full product qualification. Superpowers 7.0.2 remains pending.
- The OpenAI tunnel-client 0.0.22 remains a candidate; no existing production tunnel or mini-PC service has been changed.
- No Home Lab runtime, API, project registry, connector or daemon is imported or called by the MCP Lab runtime.

## Latest verification findings

- Workspace-registry PR #23 CI run 47448720104 and Secret Scan run 47448719953 passed.
- All 68 unit, CLI, workspace-state, artifact-safety, Codebase Memory and MCP integration tests passed in 1.019s.
- Separate bootstrap-hardening PR #24 passed CI run 47448754347 and secret scan 47448754316; all 56 tests passed in 1.019s, including redirect and archive-expansion rejection.
- Performance baseline PR #28 passed CI run 47448600295 and secret scan 47448600286; 55 tests passed, and the benchmark recorded CLI status 729.7 ms median and MCP lab_status 8.0 ms median on the hosted runner.
- PR #29 — CLI lazy-import optimization: an earlier equivalent revision passed CI run 47451002058 and Secret Scan run 47451002072 (72 tests). Same-runner medians improved CLI status from 834.9 ms to 78.9 ms (-90.6%) and component listing from 1,178.6 ms to 427.7 ms (-63.7%). The rebased current head adds stricter command-level import regression tests and a repeatable benchmark smoke; fresh hosted CI is pending.
- PR #95 — bounded OpenSpec lifecycle on the shared runner and registered-workspace resolver. The current adapter uses registered IDs only, rejects unsafe archive/source/destination paths and revalidates the workspace identity after binary lookup. Exact-head hosted CI remains unqualified.
- OpenSpec 2.3.0 official standalone artifact checksum/version verification and strict greenfield-platform validation passed.
- Beads 1.3.4 official amd64 artifact digest/version verification and isolated task/dependency/ready-work/Dolt backup/restore lifecycle passed.
- The Beads fixture disabled anonymous telemetry and verified that an existing AGENTS.md is not overwritten.
- Codebase Memory 0.12.1 official Linux amd64 artifact digest, byte size and executable version were verified. CI matched the checkout HEAD to GITHUB_SHA before the synchronous fast index, verified a clean checkout afterward, checked metadata_match coverage, graph search, inbound trace_path and the restricted scout MCP STDIO profile.
- Codebase Memory 0.12.1 reports live Git context in verbose index_status; it does not persist the Git SHA that produced the published graph. MCP Lab's CLI records an atomic exact-revision receipt and requires a registered workspace ID for indexing/status; arbitrary paths and roots replaced by symlinks are rejected.
- The installer tests cover wrong digests, untrusted redirects, archive traversal, symlinked state, idempotence, binary receipt integrity and supported Linux architecture mapping.
- Canonical Beads workspace initialization, ARM64 execution and canonical local task workflow remain pending. The bounded OpenSpec adapter is implemented in PR #95 but awaits exact-head CI and archive-smoke qualification. Codebase Memory signed-checksum verification, ARM64 and incremental reindex/rebuild/recovery remain pending; the MCP Lab-owned exact-revision receipt, CLI stale-evidence gate and Core-level read-only Scout graph adapter are implemented. Superpowers skill discovery remains pending.
- No uv.lock is committed yet; a hash-locked transitive Python dependency set remains an explicit packaging task.
- Repository hygiene audit of the current 52-file tree found no tracked generated caches, downloaded binaries, databases, logs, build outputs or zero-byte files. No deletion was justified. PR #62 now ignores explicit local-state/build/cache artifacts while keeping generic product directories and shared editor configuration trackable.

## Current engineering cycle

- The active branch `refactor/shared-bounded-process-runner-current` is based on the latest PR #29 head, not the older pre-rebase CLI commit.
- Codebase Memory's duplicated subprocess implementation is being replaced by one internal `mcp_lab._process` runner for concurrent pipe draining, deadlines, per-stream/total output limits and process-group cleanup.
- The Codebase adapter keeps its existing 2 MiB per-stream budget and domain-specific errors; the shared helper adds no dependency, daemon, container or network hop.
- Tests cover concurrent stdout/stderr capture, native exit codes, per-stream and total limits, invalid inputs and descendant cleanup after the original process exits. A new regression test also verifies that descendants receive time to complete SIGTERM handlers before forced termination.
- PR #75 hosted CI and Secret Scan attempts failed before runner assignment (`runner_id=0`, empty runner name, zero steps); no suite or scan ran on this exact head. The current shared process suite contains 10 focused tests, including graceful shutdown and descendant cleanup; exact-head execution remains pending.
- OpenSpec lifecycle is now implemented in PR #95, stacked on the registered-workspace resolver in PR #92 and shared process runner in PR #75; exact-head hosted qualification remains pending.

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
- PR #29 — defer MCP server imports from operator commands. Earlier implementation CI/Secret Scan passed (72 tests); same-runner benchmark medians improved CLI status from 834.9 ms to 78.9 ms and components list from 1,178.6 ms to 427.7 ms. The current head adds stricter import-boundary tests and benchmark smoke; fresh CI is pending.
- PR #31 — reduce Git snapshot process overhead: CI run 47452815575 and secret scan 47452815160 pass after preserving registered-workspace and bounded-process guardrails; combines Git root and HEAD into one process.
- PR #32 — pass project identity to the Codebase Memory scout smoke: CI and secret scan pass.
- PR #33 — install pinned Superpowers through Codex Marketplace: CI and secret scan pass; real supported-harness skill discovery remains pending.
- PR #34 — require managed Codebase Memory operations to use registered workspaces: CI and secret scan pass.
- PR #35 — pass project identity to the Codebase Memory scout verifier: CI and secret scan pass.
- PR #36 — harden Codebase Memory receipt/state metadata and Git snapshot execution: CI run 47454022501 and secret scan 47454022428 pass; adds descriptor-based no-follow checks, strict schema/permission validation and bounded reads; stacked on PR #31.
- PR #41 — Core-level freshness-gated Codebase Memory Scout gateway: CI run 47455884520 and secret scan 47455884458 pass; search is restricted to receipt-verified paths and trace is navigation-only.
- PR #44 — batch exact Codebase Memory coverage checks for index and graph freshness; up to 128 paths are checked in one native process; CI and Secret Scan pass (93 tests).
- PR #49 — resolve the workspace ID and product root once per graph request; remove nested registry reads and duplicate canonicalization; CI and Secret Scan pass (93 tests).
- PR #53 — defer Codebase Memory adapter imports until explicit index/graph operations; CI and Secret Scan pass (92 tests).
- PR #95 — bounded OpenSpec lifecycle adapter; the latest implementation includes registered workspace IDs, a shared ProcessResult, archive/source/destination symlink/hard-link checks and a scratch smoke that asserts merged delta requirements. Hosted exact-head verification remains pending.
- PR #55 — documentation-only architecture/roadmap reconciliation; latest CI and Secret Scan attempts and targeted job reruns ended before any workflow step, so the exact head remains unverified.
- PR #62 — align .gitignore with generated/local-state policy. Direct audit of its head found 52 tracked files (295,586 bytes), no zero-byte files, duplicate basenames or generated/cache/database/log/build/local-state artifacts; no tracked files were deleted. Latest CI/Secret Scan attempts and targeted reruns ended before any workflow step.
- PR #58 — validate coverage paths once and reuse one allowlisted environment; the latest hosted CI and Secret Scan attempts ended before any job step or log was produced, so the new assertion is not yet verified.
- PR #60 — add a no-follow `lstat` root recheck before receipt access; latest hosted jobs ended before any step/log, so the regression test remains unverified.
- PR #51 — preserve Scout pagination completeness after verified-path filtering; latest hosted jobs ended before any step/log, so the regression tests remain unverified.
- PR #56 — terminate the full Codebase Memory process group on timeout and adapter exit; the latest CI/Secret Scan attempts and targeted job reruns ended before any workflow step, so the descendant-process regression remains unverified.
- PR #48 — serialize concurrent component installation with a private per-target lock; latest hosted CI and Secret Scan attempts ended before any job step/log.
- PR #57 — cap total declared archive expansion; its head is based on PR #48's current head and GitHub reports it mergeable. An equivalent earlier revision passed CI (96 tests) and Secret Scan, but the latest head and its targeted reruns ended before any workflow step, so current-head verification remains pending.

## P0 — Reliable CI and security signal

- [x] Keep full-history and working-tree secret scans blocking.
- [x] Re-run push and pull-request CI and secret scanning after verified baseline changes.
- [x] Validate the active OpenSpec change with the pinned standalone CLI in strict mode.
- [x] Keep CI and Secret Scan green on the verified baseline PRs #44, #49 and #53.
- [ ] Restore executable hosted CI/Secret Scan runs for the current heads of #29, #37, #48, #55, #56, #57, #58, #60, #51 and #62 before marking their changes verified. Targeted reruns for #55, #56, #57 and #62 also ended before the first workflow step; this is infrastructure evidence, not a code test or a secret-scan result.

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
- [x] Add a disposable scratch-workspace archive smoke that verifies every delta requirement is merged into its main spec.
- [ ] Execute that smoke on an assigned hosted runner.
- [x] Verify Codebase Memory 0.12.1 amd64 artifact digest/version, exact workflow Git SHA, clean synchronous indexing, metadata_match, graph search, inbound trace and restricted scout MCP profile in CI.
- [x] Implement the MCP Lab-owned atomic Codebase Memory index receipt and fail-closed CLI freshness status for explicit registered workspaces.
- [x] Harden receipt reads/writes, lock files and state directories with no-follow descriptors, strict owner/mode checks, complete schema validation and bounded short-read handling (PR #36; CI and secret scan pass).
- [ ] Verify signed checksum and ARM64; implement incremental reindex/rebuild/recovery.
- [x] Enforce the freshness gate on every agent-facing graph call through the Core-level Scout adapter; search is restricted to exact verified paths and trace is navigation-only.
- [x] Batch exact coverage checks for indexing and graph freshness into one bounded native call (PR #44; up to 128 paths).
- [x] Resolve registered workspace identity once per graph request and reuse it across freshness validation and execution; remove redundant registry reads and canonical-path resolution.
- [x] Defer Codebase Memory adapter imports until explicit index or graph operations; ordinary CLI status and MCP server initialization no longer import it.
- [ ] Reuse validated coverage paths and one subprocess environment across graph freshness and execution (PR #58; hosted verification pending).
- [ ] Recheck the resolved workspace root with a no-follow `lstat` before receipt access (PR #60; hosted verification pending).
- [ ] Preserve the upstream Scout pagination signal after exact verified-path filtering (PR #51; hosted verification pending).
- [ ] Terminate the full Codebase Memory process group on timeout, output-limit failure and adapter exit (PR #56; hosted verification pending).
- [ ] Install Superpowers 7.0.2 through the supported agent skills path and verify discovery.
- [ ] Exercise one end-to-end engineering change using all four Developer Ecosystem components.

## P3 — Bounded native adapters and lifecycle

- [ ] Add allowlisted Beads operations using fixed argv, explicit cwd, environment allowlists, deadlines, output caps and cancellation; Codebase Memory Scout graph access is implemented in PR #41.
- [ ] Reuse the shared bounded process runner for all native adapters; Codebase Memory is migrated in the current branch and OpenSpec remains to be ported.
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

## Current engineering cycle — registered workspace resolution

- PR #92 centralizes canonical workspace-ID resolution in `mcp_lab.state.resolve_workspace`; Codebase Memory delegates to it.
- Codebase Memory now delegates to the shared resolver and maps its typed error into CodebaseMemoryError; no duplicate path-resolution policy remains in that adapter.
- The resolver reads only one registered ID, never scans or auto-registers directories, and rejects missing, non-canonical and symlink-replaced roots.
- PR #95 consumes the shared resolver for every OpenSpec operation; no raw workspace path is accepted.
- The OpenSpec adapter validates archive, source delta and destination spec targets, including symlink/hard-link rejection and filesystem-identity comparison before and after binary lookup.
- The shared process suite contains 10 focused cases; the OpenSpec adapter suite contains 23 cases. Exact-head state/Codebase/OpenSpec tests and hosted CI/Secret Scan remain pending; do not mark PRs #75, #92 or #95 qualified until they execute.

## Current engineering cycle — PRs #75, #92 and #95

- PR #92 centralizes canonical workspace-ID resolution in `mcp_lab.state.resolve_workspace`; Codebase Memory delegates to it.
- PR #95 uses the same resolver and the shared `mcp_lab._process` runner. It does not introduce another workspace-root resolver, process supervisor or OpenSpec engine.
- Every OpenSpec operation requires a registered `workspace_id`; archive also requires `--confirm`. Native OpenSpec retains validation and owns schema/delta/archive semantics.
- Archive checks the active change, source delta tree, archive directory and destination spec merge targets; symlinked and hard-linked source/destination files are rejected. Filesystem identities are compared before and after pinned-binary lookup to detect replacement by another real directory or file.
- CI registers the repository and a disposable archive copy in a temporary state directory. It verifies the native archive merged requirement headings into the expected main spec files and did not move the repository's active change.
- The full unit suite, strict OpenSpec validation, scratch archive smoke and Secret Scan remain unverified on this exact branch. Prior hosted runs have failed before runner allocation or been cancelled before steps.
- ADR 0022 records the OpenSpec lifecycle boundary; ADR 0019 is left for the parallel dependency-lock decision.
- No files were deleted: no additional tracked files have been proven unused.
