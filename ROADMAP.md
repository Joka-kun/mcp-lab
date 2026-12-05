# MCP Lab — ROADMAP

**Updated:** 2026-12-05  
**Product direction:** Standalone self-hosted AI developer + infrastructure platform  
**Canonical task tracker:** Beads (MCP Lab workspace bootstrap pending)  
**Latest verified baseline:** PR #44 (93 tests), PR #49 (93 tests) and PR #53 (92 tests) passed CI and Secret Scan.
**Integration anchor:** `perf/cli-lazy-server-imports` (PR #29; verified CLI performance baseline).
**Current working branch:** `perf/artifact-inventory-final-current-stack-20261205` (PR #141, child of PR #122 → #113 → #95 → #124 → #92 → #75).
**Parallel work:** PR #29 (CLI lazy imports), #75 (shared bounded process runner), #92 (registered workspace resolver), #95 (OpenSpec lifecycle), #97 (generated-artifact ignore policy), #107 (process descendant cleanup), #113 (bounded OpenSpec archive scan), #114 (reproducible Python dependencies), #122 (exact Scout coverage), #141 (artifact inventory/evidence and single-stat optimization), #48 → #57 (installer hardening).
**Unverified heads:** PRs #75, #92, #95, #97, #113, #114, #122, #124, #127 and #141. Hosted CI/Secret Scan attempts on the implementation stack ended before runner assignment (`runner_id=0`, zero steps and no job logs). No exact-head tests or scans are claimed.
**Draft PR stacks:** #75 → #92 → #124 → #95 → #113 → #122 → #141; #127 is a focused child of #124; #97 and #114 remain parallel on #75.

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
- PR #95 — bounded OpenSpec lifecycle adapter using registered workspace IDs and the shared process runner. It includes archive/source/destination symlink and hard-link checks plus a scratch smoke that verifies merged delta requirements; exact-head hosted qualification remains pending.
- PR #113 — bounded archive preflight streams the delta-spec tree, rejects more than 4,096 entries or 32 directory levels, and sorts the bounded filesystem-identity snapshot. It also fixes the OpenSpec test fixture's missing changes/specs roots; 31 adapter test methods are present, but not executed on this exact head.
- PR #122 — exact Scout coverage contract requires matching generation, complete hash records, exact path totals, no continuation, and one unique row matching each requested path; malformed, missing, duplicate, unrequested and mismatched rows fail closed.
- PR #131's one-lstat-per-segment and shared-I/O-chunk changes are folded into PR #141; the zero-byte `scripts/__init__.py` package markers are retained because they define an explicit regular-package boundary.
- PR #141 — installer hot-path and single-stat inventory optimization defers download/archive imports, removes repeated cached-manifest validation, and shares typed verified component evidence so Codebase Memory no longer reparses its install receipt. MCP inventory may skip only the binary hash when it explicitly marks integrity_verified=false; CLI and Codebase Memory retain full verification. It also uses one no-follow `lstat` per existing state-path segment and one shared 1 MiB I/O chunk constant. No performance percentage is claimed without same-host measurements.
- ADR numbering: ADR #0019 records reproducible Python dependency locking (PR #114); the shared process runner is ADR #0021; the OpenSpec lifecycle is ADR #0022; artifact inventory/evidence is ADR #0023.
- OpenSpec 2.3.0 official standalone artifact checksum/version verification and strict greenfield-platform validation passed.
- Beads 1.3.4 official amd64 artifact digest/version verification and isolated task/dependency/ready-work/Dolt backup/restore lifecycle passed.
- The Beads fixture disabled anonymous telemetry and verified that an existing AGENTS.md is not overwritten.
- Codebase Memory 0.12.1 official Linux amd64 artifact digest, byte size and executable version were verified. CI matched the checkout HEAD to GITHUB_SHA before the synchronous fast index, verified a clean checkout afterward, checked metadata_match coverage, graph search, inbound trace_path and the restricted scout MCP STDIO profile.
- Codebase Memory 0.12.1 reports live Git context in verbose index_status; it does not persist the Git SHA that produced the published graph. MCP Lab's CLI records an atomic exact-revision receipt and requires a registered workspace ID for indexing/status; arbitrary paths and roots replaced by symlinks are rejected.
- The installer tests cover wrong digests, untrusted redirects, archive traversal, symlinked state, idempotence, binary receipt integrity and supported Linux architecture mapping.
- Canonical Beads workspace initialization, ARM64 execution and canonical local task workflow remain pending. OpenSpec list/show/strict-validate/archive is implemented in PR #95 but awaits exact-head CI and archive-smoke qualification. Codebase Memory signed-checksum verification, ARM64 and incremental reindex/rebuild/recovery remain pending; the MCP Lab-owned exact-revision receipt, CLI stale-evidence gate and Core-level read-only Scout graph adapter are implemented. Superpowers skill discovery remains pending.
- PR #114 adds `uv.lock` with pinned runtime packages and registry artifact hashes for Python 3.12–3.13, and pins uv 0.10.0. It is a separate branch on PR #75; exact-head lock validation and CI remain pending, and no lockfile has been merged into the default branch.
- Repository hygiene audit of the current PR #95 base found 75 tracked files (405,629 bytes), including two empty Python package markers (`scripts/__init__.py` and `scripts/benchmarks/__init__.py`), which are retained. No tracked caches, databases, logs, downloaded binaries or build outputs were found; no deletion was justified. PR #97 adds preventive ignore rules without deleting files.

## Current engineering cycle

- PR #75 is the canonical shared bounded process runner. It centralizes argv/environment/timeout/output validation, concurrent pipe draining and process-group cleanup without a daemon or new runtime dependency; the 10 focused process tests remain unexecuted on the exact head.
- PR #92 adds one registered-workspace resolver in state.py and makes Codebase Memory reuse it; workspace registration remains metadata-only and never scans project contents.
- PR #95 adds the bounded OpenSpec lifecycle on registered workspace IDs. It uses fixed native commands, explicit archive confirmation, symlink/hardlink protections and a disposable-copy archive smoke; 29 adapter tests are committed. PR #113 adds the bounded scan and fixes the missing fixture roots, bringing that suite to 31 test methods.
- ADR numbering: ADR #0019 is reserved for the Python dependency-lock decision (PR #114); the shared process runner is ADR #0021; the OpenSpec lifecycle is ADR #0022.
- PR #122 is the exact Scout coverage-response child, stacked on the current PR #95: exact totals, no continuation, one-to-one requested/returned paths and duplicate-request rejection before native process launch.
- PR #141 is the dedicated artifact-import, cached-manifest-validation, component-evidence and single-stat inventory optimization child of PR #122; PR #127 separately exposes the OpenSpec lifecycle CLI on PR #124; PR #72 defers server domain adapters until tool invocation; PR #97 handles generated-file ignores; PR #114 tracks reproducible Python dependency locking.
- Path-based OpenSpec variants and alternate runner branches are superseded; do not merge PR #37/#55/#69/#73/#77/#81/#82/#83/#87/#88/#91/#93 alongside this stack.
- Current hosted CI/Secret Scan remain blocked by runner provisioning failures (`runner_id=0`, zero steps and no logs). PRs #104/#121/#113 have no exact-head test or scan pass. Do not infer a test pass from an unassigned job.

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
- PR #95 — bounded OpenSpec native lifecycle adapter; registered workspace IDs, shared ProcessResult, post-binary workspace/archive identity checks and delta-merge smoke are implemented. Exact-head CI/Secret Scan remain pending.
- PR #97 — generated-artifact/local-state ignore policy rebased on the latest PR #75 head. The 66-file audit retains two empty Python package markers and found no tracked caches, databases, logs, downloaded binaries or build outputs; no files were deleted. Exact-head CI/Secret Scan remain blocked before runner assignment.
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
- [ ] Restore executable hosted CI/Secret Scan runs for the current heads of #29, #48, #56, #57, #58, #60, #51, #75, #92, #95, #97, #113, #114, #122, #124, #127 and #141 before marking their changes verified. Recent attempts on the implementation stack ended before runner assignment or any workflow step; this is infrastructure evidence, not a code test or a secret-scan result.

## P1 — Self-contained bootstrap and reproducible runtime

- [x] Add a hash-locked Python runtime dependency lock for Python 3.12–3.13 and pin uv 0.10.0 (PR #114; hosted verification pending).
- [ ] Verify `uv lock --check`, locked sync, hash-preserving wheel installation and the full test suite on an executable hosted runner.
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
- [x] Reuse the shared bounded process runner in Codebase Memory and OpenSpec; Beads remains to be migrated.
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

## Current engineering cycle — OpenSpec single-pass workspace validation

- PR #92 centralizes canonical workspace-ID resolution in `mcp_lab.state.resolve_workspace`.
- Codebase Memory now delegates to the shared resolver and maps its typed error into CodebaseMemoryError; no duplicate path-resolution policy remains in that adapter.
- The resolver reads only one registered ID, never scans or auto-registers directories, and rejects missing, non-canonical and symlink-replaced roots.
- PR #95 consumes this resolver for every OpenSpec operation; every operation requires a registered `workspace_id`, and raw filesystem paths are not accepted.
- Repeated PR #95 exact-head CI, Secret Scan and push-scan attempts have failed before runner assignment (`runner_id=0`, no steps), including retries. No tests or secret scanning ran on these heads. The workflow is active and parses; hosted runner provisioning remains blocked.
- CI's MCP STDIO smoke validates all six canonical tools with a runner-local state directory; the previous two-tool expectation was stale and has been corrected.
- The OpenSpec adapter resolves the workspace once, snapshots workspace, changes/specs roots and archive-target identities, then rechecks them after binary lookup without a second registry/realpath resolution. PR #113 adds streaming bounded archive traversal (4,096 entries, 32 directory levels) and deterministic identity snapshots; the child process uses a fixed system PATH and a regression test ensures caller PATH/secrets are not inherited. Its 31 adapter tests, state/Codebase tests, strict OpenSpec validation and scratch archive smoke still need an assigned hosted runner.
