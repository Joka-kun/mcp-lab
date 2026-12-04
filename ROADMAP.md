# MCP Lab — ROADMAP

**Updated:** 2026-12-05  
**Product direction:** Greenfield self-hosted AI developer + infrastructure platform  
**Canonical task tracker:** Beads (not yet initialized for this repository)

This is the persistent milestone/status roadmap. Individual tasks and dependencies belong in Beads once the repository has a real Beads workspace; this file is not a parallel task tracker.

## Verified baseline

- Repository: Joka-kun/mcp-lab.
- Working branch: feat/greenfield-core, created from main commit 76a7d57.
- Verified implementation and workflow head: f662d62.
- Core implementation commit: 1789eed.
- The branch intentionally starts from main, not from the legacy migration branch or stacked Draft PR #21.
- Four mandatory upstream components are pinned as candidates with exact Linux amd64/arm64 artifact digests where applicable.
- The first-party MCP Core exposes lab_status and developer_components over stdio.
- No production tunnel, mini-PC service, host runtime or Home Lab project has been modified.

## Implemented in this work session

- Replaced the placeholder service/package layout with one small src/mcp_lab package.
- Added a first-party MCP server using MCPServer from the official MCP Python SDK 2.3.0.
- Added read-only Core and Developer component status tools.
- Added a strict component manifest validator; unqualified components cannot be promoted to active by editing the manifest alone.
- Added pinned candidate artifacts for Beads 1.3.4, OpenSpec 2.3.0, Codebase Memory 0.12.1 portable builds, Superpowers 7.0.2, and tunnel-client 0.0.22.
- Removed the old multi-service/package skeleton, unused generic tool registry and unused permission package from the clean product branch.
- Added in-process and real stdio MCP tests.
- Added a narrow Gitleaks fingerprint baseline for two verified false positives: Git commit identifiers in older ROADMAP.md revisions. No credential pattern or broad file/path exemption was added.
- Opened Draft PR #22 against main so the greenfield product diff does not inherit migration history. The old stacked Draft PR #21 is closed as superseded.

## Verification state

- Five manifest unit tests passed in the local working container.
- GitHub CI run #443 (push) and run #444 (pull request) passed on the initial Core implementation commit.
- GitHub CI executed all 7 tests in 0.965 seconds: five manifest tests, one in-process MCP initialize/list/call test and one real stdio initialize/list/call test.
- The latest push CI run #478 and PR CI run #479 passed on the verified implementation head.
- Both CI paths installed the pinned MCP SDK, validated the manifest, ran all unit/MCP integration tests, compiled source/tests, validated JSON and checked whitespace.
- Gitleaks CLI 8.30.1 passed both push and pull-request scans on the verified implementation head. It was installed from the official release asset with a verified SHA-256.
- The history scan's two generic-api-key findings were verified as 40-character Git commit IDs in ROADMAP.md, not credentials. Their exact fingerprints are ignored; the working-tree scan remains active. Gitleaks push run #823 and PR run #824 passed.
- The secret-scan workflow uses only read permissions and no licensed GitHub Action.
- OpenSpec CLI validation, Beads initialization, Codebase Memory indexing and Superpowers skill discovery are pending; the available Home Lab project registry does not contain this GitHub repository.
- No uv.lock is committed yet; the exact direct SDK and build dependencies are pinned in pyproject.toml. A hash-locked transitive dependency set remains an explicit packaging task.

## Priority roadmap

### P0 — Greenfield product architecture

- [x] Define the two product domains and mandatory Developer Ecosystem.
- [x] Keep Beads, OpenSpec, Codebase Memory and Superpowers as independent upstream authorities.
- [x] Choose one canonical MCP Core and native adapters; reject a generic gateway by default.
- [x] Separate the clean product branch from the migration branch.

### P1 — Minimal MCP Core

- [x] Implement the official SDK-based MCP server.
- [x] Implement read-only lab_status and developer_components tools.
- [x] Add manifest validation and candidate-only state enforcement.
- [x] Add in-process and stdio initialize/tools/list/tool-call tests.
- [x] Obtain passing GitHub CI results for push and pull request.
- [x] Replace the licensed Gitleaks Action with the pinned upstream CLI.
- [x] Verify blocking Gitleaks scans of branch history and working tree on push and pull request.
- [ ] Add a minimal, reproducible self-hosted container and tunnel-client launch path.
- [ ] Generate and verify a hash-locked transitive dependency lock for supported platforms.

### P2 — Bootstrap the native Developer Ecosystem

- [ ] Initialize the project-owned Beads workspace and create real task/dependency records.
- [ ] Install and verify Beads 1.3.4 on amd64 and arm64; test create/list/claim/dependency/close and backup/restore.
- [ ] Install OpenSpec 2.3.0 standalone binaries; validate this change and exercise archive lifecycle.
- [ ] Install Codebase Memory 0.12.1 portable binaries; index this exact commit and verify SHA, status and coverage.
- [ ] Install Superpowers 7.0.2 through the supported Codex plugin/skills path and verify discovery.
- [ ] Exercise the complete native workflow on an MCP Lab change.

### P3 — Bounded native adapters and lifecycle

- [ ] Add allowlisted Beads, OpenSpec and Codebase Memory operations using fixed argv, explicit cwd, environment allowlists, deadlines and output caps.
- [ ] Add component install/doctor/update/backup/restore/rollback with checksum/signature verification and side-by-side activation.
- [ ] Reject stale Codebase Memory evidence before graph-based answers.
- [ ] Keep Superpowers installation agent-side; do not create a server for it.

### P4 — ChatGPT and local-agent access

- [ ] Qualify tunnel-client 0.0.22 in an isolated profile.
- [ ] Verify ChatGPT connector behavior and multi-channel routing.
- [ ] Keep one active tunnel-client process per tunnel ID for stdio bindings.
- [ ] Verify local stdio and remote SSH stdio independently.
- [ ] Do not change any existing production tunnel during qualification.

### P5 — Infrastructure profile

- [ ] Add read-only host diagnostics and scoped file/project operations.
- [ ] Add SSH with host-key verification and named remote operations.
- [ ] Add Docker inventory through a restricted read-only boundary; never mount the raw Docker socket into Core.
- [ ] Add privileged mutations only through separately reviewed helpers and explicit confirmation.

### P6 — Independent product acceptance

- [ ] Clean-room amd64 and arm64 installation.
- [ ] Real end-to-end change using all four Developer Ecosystem components.
- [ ] Positive and negative workspace/permission tests.
- [ ] Backup/restore and component rollback drills.
- [ ] Startup, RSS, idle CPU, MCP latency, indexing time and concurrency baselines.
- [ ] Independent security and architecture review.

## Cleanup policy

The following main-branch placeholders and legacy design artifacts were removed from the clean product branch because they had no executable consumers in the new Core: empty apps, deploy, integrations, ops, packages and services scaffolding; disconnected policy/tool-registry packages; old environment-specific compatibility/version snapshots; and source-admission/migration-era docs. Git history retains the original work. No production service or external project data was deleted.

## Update policy

After every project-changing request/session, update the exact branch HEAD, CI evidence, actual component qualification state, blockers and next actions. Never mark planned or partially checked work complete.
