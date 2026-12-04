# MCP Lab — ROADMAP

**Updated:** 2026-12-05  
**Product direction:** Greenfield self-hosted AI developer + infrastructure platform  
**Canonical task tracker:** Beads (not yet initialized for this repository)  
**Latest verified implementation commit before Beads qualification update:** be55c73a41f5  
**Draft PR:** #22 — Greenfield MCP Lab: clean Core foundation and upstream manifest

This is the persistent milestone/status roadmap. Individual tasks and dependencies belong in Beads once the repository has a real Beads workspace; this file is not a parallel task tracker.

## Verified baseline

- The greenfield branch starts from main and is independent of the legacy migration branch.
- The current product tree is deliberately small: one MCP Core package, one candidate component manifest, focused tests, CI and product/architecture docs.
- The only implemented MCP tools are lab_status and developer_components.
- The official MCP Python SDK 2.3.0 passes in-process and real STDIO protocol tests.
- OpenSpec 2.3.0 is pinned to the official standalone Linux x64 release asset. CI verifies the official SHA-256 and strictly validates the active change.
- Beads 1.3.4 is pinned to the official Linux amd64 release asset. CI verifies its SHA-256 and runs a scratch task/dependency lifecycle without touching the canonical project workspace.
- Beads 1.3.4, Codebase Memory 0.12.1 and Superpowers 7.0.2 remain candidates, not installed or qualified.
- The OpenAI tunnel-client 0.0.22 remains a candidate; no existing production tunnel or mini-PC service has been changed.

## Latest verification findings

- Push CI run 47433846273 and pull-request CI run 47433855310 passed.
- The nine manifest and MCP protocol tests passed. Component pin validation, Python compilation and JSON validation also passed.
- OpenSpec 2.3.0 standalone artifact checksum and version verification passed. Strict validation returned valid=true for greenfield-platform.
- Push secret-scan run 47433846228 and pull-request secret-scan run 47433855220 passed. Both full Git-history and working-tree scans are blocking.
- Two historical generic-api-key matches were verified as actual Git commit IDs in older ROADMAP revisions, not credentials. Only their two exact fingerprints are allowlisted in .gitleaksignore; there is no rule-wide suppression or broad baseline.
- The setup-python v7.1.0 action completed successfully on fresh CI runs; the earlier resolution error did not reproduce. No downgrade is needed.
- The component-summary hot path reads the cached manifest without deep-copying the entire manifest on each MCP tool call. It still returns fresh dictionaries so callers cannot mutate the cached data.
- The manifest validator rejects boolean schema_version values instead of accepting Python's True == 1 behavior.
- Contributor and agent instructions reflect the actual project layout and the risk of OpenSpec init/update rewriting agent files.
- OpenSpec strict validation is qualified in CI. Its full proposal/validate/archive lifecycle remains pending.
- Canonical Beads workspace initialization, ARM64 execution and remote Dolt push/pull remain pending. Scratch Dolt backup/restore now passes. Codebase Memory indexing and Superpowers skill discovery remain pending.
- No uv.lock is committed yet; a hash-locked transitive dependency set remains an explicit packaging task.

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
- [x] Reject boolean schema versions.
- [x] Correct stale contributor instructions to match the current project layout.
- [x] Add OpenSpec 2.3.0 config and strict CI validation using the verified standalone release artifact.
- [x] Add Beads 1.3.4 amd64 scratch workflow with dependency gating, claim/close, Dolt backup/restore and AGENTS.md preservation.

## P0 — Reliable CI and security signal

- [x] Verify the setup-python action pin on fresh workflow runs.
- [x] Attribute both historical Gitleaks findings to SHA-256 Git commit IDs.
- [x] Keep the current working-tree scan clean.
- [x] Add only the two exact fingerprints to the ignore file and keep full-history scanning blocking.
- [x] Re-run push and pull-request CI and secret scanning after the changes.
- [x] Verify the active OpenSpec change with the pinned standalone CLI in strict mode.

## P1 — Minimal reproducible runtime

- [ ] Generate a hash-locked transitive Python dependency lock for supported platforms.
- [ ] Add a minimal, reproducible self-hosted container only if it preserves a real deployment requirement.
- [ ] Qualify the official tunnel-client in a separate profile without changing the existing production tunnel.

## P2 — Bootstrap native Developer Ecosystem

- [ ] Initialize the project-owned Beads workspace and create real task/dependency records.
- [x] Verify Beads 1.3.4 amd64 artifact and isolated create/dependency/ready/claim/close lifecycle in CI.
- [ ] Verify Beads ARM64 execution and canonical Dolt remote push/pull.
- [x] Verify OpenSpec 2.3.0 release digest and strict validation of this change in CI.
- [ ] Exercise OpenSpec create/validate/archive lifecycle in an isolated project copy.
- [ ] Install Codebase Memory 0.12.1 portable binaries; index this exact Git revision and verify checksum, status and coverage.
- [ ] Install Superpowers 7.0.2 through the supported agent skills path and verify discovery.
- [ ] Exercise one end-to-end engineering change using all four components.

## P3 — Bounded native adapters and lifecycle

- [ ] Add allowlisted Beads, OpenSpec and Codebase Memory operations using fixed argv, explicit cwd, environment allowlists, deadlines, output caps and cancellation.
- [ ] Add component install/doctor/update/backup/restore/rollback with checksum/signature verification and side-by-side activation.
- [ ] Reject stale Codebase Memory evidence before graph-based answers.
- [ ] Keep Superpowers installation agent-side; do not create a daemon.

## P4 — ChatGPT and local-agent access

- [ ] Qualify tunnel-client 0.0.22 in an isolated profile.
- [ ] Verify ChatGPT connector behavior and multi-channel routing.
- [ ] Keep one active tunnel-client process per tunnel ID for stdio bindings.
- [ ] Verify local stdio and remote SSH stdio independently.
- [ ] Do not change any existing production tunnel during qualification.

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

## Cleanup policy

- Keep only files with an active implementation, test, CI, product, architecture, security or operational purpose.
- Do not delete useful ADRs, upstream provenance, acceptance criteria or roadmap history merely to reduce file count.
- Keep generated state, caches, downloaded binaries, credentials and model artifacts outside Git.
- Remove obsolete files only after checking all source, test, workflow and documentation references.

## Update policy

After every project-changing request/session, update the exact branch baseline, CI evidence, actual component qualification state, blockers and next actions. Never mark planned or partially checked work complete.
