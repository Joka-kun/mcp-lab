# MCP Lab — ROADMAP

**Last updated:** 2026-12-04 (work session started at 23:47, UTC+03:00)  
**Product direction:** greenfield self-hosted AI infrastructure + developer platform  
**Canonical task tracker:** Beads (not yet initialized in this repository)

This file is the persistent milestone/status roadmap. Task-level work and dependencies belong in Beads once its native CLI is installed and initialized. Do not duplicate a task backlog here.

## 1. Verified current state

### Repository baseline

- Repository: [Joka-kun/mcp-lab](https://github.com/Joka-kun/mcp-lab).
- Greenfield work branch: `feat/greenfield-product`, based on `feat/lean-runtime-migration`.
- Baseline commit before this change: `f0ccd68bccc54820c66b9c1b7fcb881cb9a0274b36e2cb0e0b76c53e33546cf6`.
- Earlier repository-contract CI and secret-scan runs passed on ancestor head `969603b` (CI #429 / Secret scan #780).
- Exact baseline `f0ccd68` and this greenfield commit require fresh CI evidence; earlier CI is not evidence for the new commit.

### Implemented scaffold

- Dockerfile and Compose-based project-local deployment scaffold.
- Small operator/control-plane CLI.
- Project-local configuration and secret handling.
- Non-root/read-only container defaults and secret separation.
- Pinned dependency and artifact checks in the existing scaffold.
- Unit and repository-contract CI.

### Product capabilities not yet implemented or qualified

| Capability | Actual state |
|---|---|
| Greenfield canonical MCP Core | Not implemented |
| ChatGPT tunnel against the greenfield Core | Not tested |
| Local-agent stdio against the greenfield Core | Not tested |
| Beads | Candidate v1.3.4 identified; not installed or initialized; no Beads task IDs exist |
| OpenSpec | Candidate v2.3.0 identified; initial change artifacts are authored; CLI validation not run |
| Codebase Memory | Candidate v0.12.1 identified; not installed; no repository index or revision evidence |
| Superpowers | Candidate v7.0.2 identified; not installed into an agent harness; skill discovery not verified |
| Infrastructure capability packs | Not implemented/qualified |
| Component update/rollback manager | Not implemented |
| Clean-room install, backup/restore and rollback | Pending |
| End-to-end multi-agent workflow | Pending |
| Performance baselines | Pending |

## 2. Work completed in this session

- Reframed MCP Lab as a greenfield product; legacy runtime parity is no longer an acceptance requirement.
- Established ownership for Beads, OpenSpec, Codebase Memory, Superpowers, Git/GitHub and MCP Lab Core.
- Reviewed current upstream releases and confirmed MIT licenses for the four mandatory Developer components.
- Recorded candidate versions and platform artifacts in `versions/components.lock.json`.
- Authored the greenfield architecture and three ADRs (0008–0010).
- Added `AGENTS.md` engineering rules.
- Started the OpenSpec change `greenfield-platform`; it remains unvalidated and open.
- Replaced product vision and upstream evaluation documentation with the new product scope.
- Preserved the previous migration-oriented architecture and marked legacy migration/tool-inventory documents as historical.

This is architecture/documentation/manifest groundwork. It is not a completed product implementation.

## 3. Architecture decisions

1. One canonical MCP Core; no generic second gateway.
2. Native CLI/API integration for Beads, OpenSpec and Codebase Memory.
3. Superpowers is agent-side skills/plugins, never a daemon.
4. Beads owns tasks; OpenSpec owns specifications; Codebase Memory owns derived code indexes; Superpowers owns methodology.
5. Developer profile includes all four components as mandatory first-class capabilities.
6. Minimal Core image; heavy Developer tools installed in a separate Developer profile.
7. Embedded Dolt for Beads by default; optional Dolt server only if measured multi-writer load requires it.
8. Codebase Memory results are trusted only after a successful index for the exact Git revision plus status and coverage checks.
9. No unrestricted shell, root container, Docker socket or unbounded remote execution through MCP Core.
10. Legacy migration scripts and 41/42-tool parity are not greenfield acceptance criteria.

See [architecture](docs/architecture.md) and [ADRs](docs/adr/).

## 4. Prioritized roadmap

### P0 — Make the Developer Ecosystem operational

- [ ] Obtain an execution environment with a checkout of this repository; do not reuse the separate Home Lab source workspace as if it were MCP Lab.
- [ ] Install and checksum-verify Beads v1.3.4 for the target architecture.
- [ ] Initialize Beads state under the MCP Lab state root without silently modifying global agent configuration.
- [ ] Create the MCP Lab Beads epic and dependency graph; record real Beads IDs here only after they exist.
- [ ] Install OpenSpec v2.3.0 and run its native validation against `openspec/changes/greenfield-platform`.
- [ ] Install Codebase Memory v0.12.1, restrict its allowed root/cache, index the exact repository commit, and record successful revision/coverage evidence.
- [ ] Install Superpowers v7.0.2 through the supported agent marketplace/plugin path and verify actual skill discovery.
- [ ] Exercise the complete Beads → OpenSpec → Codebase Memory → Superpowers → Git → CI workflow on a small MCP Lab change.

### P1 — Implement the product foundation

- [ ] Replace migration-centric control-plane responsibilities with a minimal greenfield MCP Core.
- [ ] Adopt the official MCP Python SDK 2.3.0 only after testing the actual server, tools, stdio and tunnel.
- [ ] Implement a bounded subprocess adapter for native developer CLIs (argv-only, fixed cwd, environment allowlist, timeouts and output caps).
- [ ] Implement component manifest, checksum/signature verification, install, doctor, update, backup and rollback.
- [ ] Add a dedicated Developer image/profile containing all four mandatory components.
- [ ] Keep the minimal Core image free of Codebase Memory, Beads and OpenSpec binaries unless a measured deployment requirement says otherwise.
- [ ] Qualify the official tunnel-client v0.0.22 in an isolated profile; do not alter any existing production tunnel.

### P1 — Infrastructure capability foundations

- [ ] Implement safe read-only Linux host diagnostics.
- [ ] Implement Docker read-only inventory/log/statistics through a restricted helper; no unrestricted Docker socket in Core.
- [ ] Implement scoped file/project operations with symlink and path-traversal protection.
- [ ] Implement SSH host verification and named remote operations.
- [ ] Add controlled mutating operations only behind separate privilege boundaries and explicit confirmations.
- [ ] Add hardware/GPU and local-LLM diagnostics.

### P2 — Reliability, concurrency and lifecycle

- [ ] Add isolated Git worktree workflows for parallel agents.
- [ ] Test Beads task claims and embedded-Dolt write serialization; evaluate server mode only if concurrency measurements require it.
- [ ] Test Codebase Memory freshness on committed revisions and explicit worktrees.
- [ ] Add independent component upgrade and rollback tests.
- [ ] Add backup/restore tests for Beads and MCP Lab state; verify OpenSpec recovery through Git.
- [ ] Add clean-room Linux amd64 and arm64 installation tests.
- [ ] Add MCP protocol, integration, regression and security tests.

### P2 — Independent acceptance and performance

- [ ] Clean-room install with no developer-specific paths, credentials or services.
- [ ] Real ChatGPT tunnel and local stdio interoperability.
- [ ] Real end-to-end developer change using all four mandatory components.
- [ ] Host/Docker/SSH/files capability acceptance with positive and negative authorization tests.
- [ ] Security and dependency scans, secret-isolation tests and path/symlink tests.
- [ ] Repeatable startup, RSS, CPU, MCP latency, indexing time, image size and concurrent-operation benchmarks.
- [ ] Independent architecture/security review where practical.

## 5. Current blockers and constraints

- The available GitHub connection can inspect and commit repository files, but this session has no shell checkout for executing `bd`, `openspec`, Codebase Memory or agent-plugin installation. Those operations must remain pending until an actual project execution environment is available.
- The separate Home Lab project registry does not contain an MCP Lab project. Its existing engineering workspace is not a substitute for this repository and must not be modified for this task.
- The existing Docker branch still contains migration-oriented code and service definitions. Their dependencies must be audited before removal; no broad deletion is authorized.
- Existing CI success is not end-to-end product acceptance.
- Component versions in `versions/components.lock.json` are candidate pins until artifact verification and native contract tests pass.
- No production service, mini-PC tunnel or router has been changed.

## 6. Next concrete action

Bootstrap the four native Developer components in a disposable checkout/build environment, create the real Beads epic, validate the OpenSpec change, and index the repository with Codebase Memory at a recorded Git SHA. Only then proceed to Core implementation under the verified workflow.

## 7. Update policy

After every project-changing request/session:

- update the verified HEAD and CI evidence;
- record what actually changed and which tests actually ran;
- update component installation/qualification state;
- record real Beads IDs only after native task creation;
- keep OpenSpec changes open until their requirements are implemented and verified;
- update blockers and next actions;
- never mark planned or partially checked work as complete.
