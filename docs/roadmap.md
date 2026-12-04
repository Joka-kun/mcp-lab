# Roadmap

Last updated: 2026-12-04 (UTC+03:00)
Update rule: this is the canonical project status. Every meaningful engineering request updates current status, next actions and the append-only request log.

## Current status

- Repository: private Joka-kun/mcp-lab.
- Main remains unchanged at 76a7d57.
- New implementation branch: feat/lean-runtime-migration, created directly from main.
- Product PR #2 remains Draft on feat/lean-runtime-migration; latest code snapshot is 87c1f24 and Docker-first ADR/docs commit is 607e0dcd; Roadmap status sync is a775e8a0.. PR #1 remains Draft as the historical Gateway prototype. Temporary validation PRs #3–#7 are closed.
- CI #91 passed on 87c1f24: 35/35 unit tests, manifest validation, Python compileall, workflow YAML and diff-check. Latest CI #94 and Secret scans #215 (push) / #216 (PR) passed on a775e8a0. Earlier CI #83/#84 and #86/#87 issues were corrected before the final passing runs.
- The product topology remains one canonical MCP server + official tunnel-client + thin CLI + standard MCP local-agent access, but deployment is now Docker-first and project-local. The host launcher is Compose-only; all application processes run in containers.
- Native tunnel-client flags used by the CLI were checked against the exact upstream v0.0.20 tag (commit c2144b0904980bcbae2636cdca4f4167e9818e0b, matching the installed build); actual local doctor execution remains pending.
- Source deployment selector: source/deployment/deploy_runtime_20261130.sh, SHA-256 2dfea78bdec5bad9b6fecefda655b13f340197c710f7ec8447c1dccf2a61408c.
- The last verified source snapshot contained 51 top-level runtime Python files; one FCC temporary module is explicitly excluded. The migration must repeat selector parity and all pinned hash checks immediately before copying.
- Seven candidate names are in the active selector; one is a reviewed basename collision where the runtime copy wins. Six candidate-only modules are added, yielding 56 Python files.
- server.py SHA-256: bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286.
- Runtime lock SHA-256: 5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11.
- The current migration script is host-oriented: it creates a repository-local .venv and runs Python/Gitleaks on the host. This implementation is superseded by the Docker-first requirement and must be replaced before any apply/install/publish run. The acceptance contract remains selector parity, Gitleaks, syntax, pinned dependencies, read-only MCP initialize/tools/list (41/42 tools), exact TOOL-CATALOGUE.json and SHA-256 binding.
- If protocol acceptance fails, only files created by that migration attempt are removed; the source tree and production remain untouched, and the isolated venv is retained for troubleshooting.
- The existing no-flag migration preflight still invokes host Python/uv/Gitleaks. It is not approved for use under the new deployment contract and must move into the pinned migration container before it is run.
- Local-agent configs now launch a stable `mcp-lab server run` wrapper; changing server.command does not require regenerating agent configuration.
- Server replacement verifies the candidate before saving the new command. SSH stdio requires an explicit remote root, BatchMode and strict host-key checking.
- The optional host systemd implementation is superseded and must be removed. Compose owns the tunnel lifecycle; the host launcher must inspect Docker metadata to prevent duplicate active containers using the same Tunnel ID.
- Product version inventory was narrowed to MCP Lab runtime and required build/security tooling; unrelated host tools were removed from the product manifest.
- Migration publish retry is now safe after a local commit but failed push: --publish retries pushing the existing commit when no staged changes remain. A regression test uses a local bare Git remote and verifies a repeated retry does not create another commit.
- This iteration did not re-read the live Home Lab source tree or run migration. The pinned hashes are the last verified source baseline; live selector parity and hash checks remain mandatory at execution time.
- mcp-lab verify performs independent MCP initialize/tools/list over stdio, validates unique names and object input schemas, and prints a deterministic catalogue SHA-256 without calling tools. It runs with the pinned venv SDK and does not require OpenAI tunnel credentials.
- No runtime files have been imported yet. No tunnel profile, service, port, firewall or router has been changed. The migration apply command remains blocked until Docker-first deployment and project-local path acceptance are implemented.
- Remaining operator qualification is container-level: build the pinned image on the mini-PC, verify non-root/project-local writes and the Docker duplicate-tunnel guard, then run tunnel-client doctor and MCP acceptance inside the container. Do not install a user systemd unit.
- Project indexes and registries are intentionally not migrated; the user approved re-registering projects after the runtime move.

## Product completion criteria

1. One repository owns the canonical MCP server, tool modules, tests, dependency lock, CLI and deployment runbook.
2. Initial setup requires a Tunnel ID and Runtime API Key; the key remains local and is referenced as file: or env:.
3. ChatGPT connects through the official tunnel-client and its existing connector.
4. Replacing the MCP server changes only the local server command; Tunnel ID, key reference and connector remain stable.
5. Any MCP-compatible local agent can connect directly over stdio; remote desktop clients can use SSH stdio.
6. The current 41/42-tool surface is verified against the imported runtime and its exact schema catalogue is stored before production cutover.
7. Production changes have a separate backup, rollback and explicit cutover.
8. A replacement MCP server passes initialize/tools/list verification before its server.command becomes active.
9. Generated local-agent configuration remains stable when server.command changes.

## Phase 0 — Architecture and repository simplification

- [x] Re-check the current main branch, PR #1 and source deployment selector.
- [x] Create a clean implementation branch from main instead of inheriting the gateway prototype.
- [x] Select direct binding to the official tunnel-client as the default.
- [x] Define stdio-first local-agent integration and SSH stdio for another LAN host.
- [x] Pass CI for the minimal CLI, migration and verifier (CI #79 and #80; Secret scans #186 and #188).
- [ ] Review and merge the lean implementation PR separately from PR #1.

## Phase 0.5 — Docker-first project-local deployment (hard gate)

- [x] Record the owner's requirement: the complete MCP Lab application must run in Docker from the selected project folder.
- [x] Audit the current PR implementation and identify host .venv, host tunnel-client, ~/.config and systemd dependencies that violate the requirement.
- [x] Confirm Docker Engine and Compose are operational on the mini-PC using read-only checks; the existing /olympus Compose project was not modified.
- [ ] Add a pinned multi-architecture Docker image containing Python, the production MCP SDK, official tunnel-client and Gitleaks.
- [ ] Add a project-root-aware Compose definition for CLI, tunnel and ephemeral stdio-agent jobs.
- [ ] Move config, secrets, HOME/XDG, state and logs under the selected project folder.
- [ ] Run containers as non-root; prohibit Docker socket, host network, privileged mode, host-home mounts and published MCP ports.
- [ ] Add a read-only source mount and containerized copy-only migration/acceptance pipeline.
- [ ] Replace systemd lifecycle and in-container-only duplicate checks with project-scoped Compose lifecycle and a host-side Docker metadata guard.
- [ ] Add Compose validation, image build, filesystem-boundary and local/SSH stdio tests.
- [ ] Only after all gates pass, reconsider the one-command migration. Production cutover remains separate.

## Phase 1 — Runtime migration

- [x] Pin the exact deployment selector, runtime server and dependency-lock hashes.
- [x] Identify the 50 active runtime modules, six candidate-only modules, one exclusion and one collision rule.
- [x] Build a copy-only migration script with source/deployment parity, secret-scan and syntax gates.
- [x] Add a full read-only dry-run that checks source parity, Python/uv, syntax and Gitleaks in a temporary directory without changing the repository.
- [x] Make --publish retry a local migration commit after a failed push without creating a duplicate commit; regression-tested with a local bare remote.
- [x] Gate publication on read-only MCP initialize/tools/list acceptance (41/42 tools); roll back newly created runtime files if acceptance fails.
- [ ] Run the one-command migration on the mini-PC.
- [ ] Review the generated 56-file SHA-256 source manifest and Gitleaks result.
- [ ] Confirm the imported runtime's dependency versions and import behavior.
- [x] Implement independent MCP initialize/tools/list verifier (mcp-lab verify); no tools are called.
- [ ] Run it against the imported runtime and record the 41/42-tool catalogue digest.
- [x] Implement deterministic tool-name/schema snapshot generation, source-manifest binding and Gitleaks scanning for the active 41/42 profile.
- [ ] Generate and review the actual 41-tool default and 42-tool configured snapshots on the mini-PC where each profile is available.

## Phase 2 — Operator workflow

- [x] Implement the local config shape: Tunnel ID, Runtime API Key reference and server argv.
- [x] Implement hidden key entry and mode-0600 secret storage.
- [x] Implement official tunnel-client doctor/run wrappers.
- [x] Implement server binding replacement without changing tunnel identity.
- [x] Implement generic MCP stdio config and optional SSH stdio config.
- [x] Separate server-only config from optional OpenAI tunnel credentials; local agents can launch without a Tunnel ID or Runtime API Key.
- [ ] Replace the host-side systemd service implementation with a project-scoped Docker Compose tunnel service.
- [ ] Mount the Runtime API Key as a project-local, read-only Docker secret; keep its reference out of image layers and command-line literals.
- [ ] Add a host-side Docker metadata guard for duplicate active Tunnel IDs across container namespaces.
- [x] Add verify-before-switch for replacement server commands.
- [x] Generate stable local-agent wrapper configuration independent of server.command.
- [ ] Qualify Compose lifecycle and the cross-container duplicate-tunnel guard on the mini-PC without touching the existing tunnel.
- [x] Verify native flag names and secret-reference support against the exact official tunnel-client v0.0.20 source.
- [ ] Run mcp-lab tunnel doctor inside the pinned container image and confirm file-backed secret/config resolution.
- [ ] Qualify v0.0.22 separately; do not upgrade the active service automatically.
- [ ] Configure the ChatGPT connector once and verify discovery after cutover.

## Phase 3 — Runtime portability and local agents

- [ ] Audit absolute paths, host IPs, environment variables and state roots in the imported modules.
- [ ] Move host-specific values into one local config file without changing tool schemas.
- [ ] Preserve default-deny behavior for privileged operations.
- [ ] Test MCP stdio with two independent local clients.
- [ ] Test SSH stdio from the desktop to the mini-PC.
- [ ] Verify tools/list parity and read-only calls.
- [ ] Re-register project identities and rebuild indexes after the move, as requested.

## Phase 4 — Production cutover

- [ ] Prepare a separate cutover plan for the new server command and tunnel-client process.
- [ ] Confirm the old tunnel-client process is stopped before starting the same Tunnel ID from MCP Lab.
- [ ] Verify doctor, readiness, MCP discovery and read-only tool calls.
- [ ] Rehearse rollback to the previous server command and profile.
- [ ] Only then promote the new service; do not change router configuration as part of this migration.

## Explicit non-goals

- No custom MCP Gateway by default.
- No second MCP tool registry.
- No new database, Redis, broker, web UI or agent orchestration service.
- No migration of old indexes, project registries, workflow/task-tracking state, caches, logs, backups or secrets.
- No automatic tunnel-client or MCP SDK major-version upgrade.
- No deletion of the original source tree.

## Historical PR #1

PR #1 is retained as a Draft research prototype. It contains a custom stdio gateway, backend contracts and tests, but it does not implement the selected direct tunnel-client binding and is not production-qualified. Do not merge it into main as the product runtime.

## Per-request engineering log

| Date | Request / increment | Result | Production impact |
|---|---|---|---|
| 2026-12-04 | Initial repository foundation | Private repository, CI, secret scan, version manifests and modular-monolith direction | None |
| 2026-12-04 | Gateway prototype and hardening | Custom gateway, route registry, stdio transport, 75 unit tests and CI history; retained in PR #1 for reference | None |
| 2026-12-04 | Clean-sheet architecture review | Selected direct binding to the official tunnel-client and one canonical MCP server; gateway is conditional, not default | None |
| 2026-12-04 | Source/deployment review | Located exact selector; verified server and lock hashes; found 50 active runtime modules plus six candidate-only modules, one exclusion and one collision rule | None |
| 2026-12-04 | Lean migration implementation | Created feat/lean-runtime-migration from main; added minimal operator CLI, copy-only migration tooling, source parity/Gitleaks/syntax/dependency gates, local-agent config and updated docs. Runtime source not yet copied. | None |
| 2026-12-04 | CLI and migration hardening | Added optional tunnel configuration so local MCP agents do not need OpenAI credentials; added SSH stdio tests, pinned Gitleaks 8.30.1 preflight and idempotent publish behavior. CI #66 passed 18/18 tests, manifest validation, compileall, YAML and diff-check; Secret scan #160 passed. Product PR #2 remains Draft. | None |
| 2026-12-04 | Final documentation validation | Updated the permanent roadmap and migration status. CI #68 passed on 7f666e0 with 18/18 tests, manifest validation, compileall, workflow YAML and diff-check; Secret scan #164 passed. | None |
| 2026-12-04 | Read-only MCP runtime verifier | Added mcp-lab verify using the pinned MCP SDK client. It launches the selected server over stdio, performs initialize and tools/list, validates unique names and object input schemas, and prints a deterministic catalogue digest without calling tools. CI #75/#76 passed 21/21 tests; Secret scans #178/#180 passed on snapshot 93f4949. Actual imported runtime verification remains pending. | None |
| 2026-12-04 | tunnel-client v0.0.20 compatibility review | Verified that the exact installed upstream tag/commit supports the CLI's native Tunnel ID, API-key reference and MCP command flags for both doctor and run. The mini-PC binary has not yet been executed through the new wrapper; that live check remains pending. | None |
| 2026-12-04 | PR #2 audit and migration publisher hardening | Audited the live PR/CI state, fixed the commit-created/push-failed retry gap, and added a local bare-remote regression test. CI #80 and Secret scan #188 passed. Systemd environment, complete single-instance detection, verify-before-switch, live source recheck and runtime import remain open. | None |
| 2026-12-04 | Second architecture review before migration | Reworked stable local-agent wrapper, verify-before-switch, SSH validation and host-key policy, systemd absolute executable paths and file-key policy, process-level duplicate-tunnel guard, and MCP 41/42 initialize/tools/list gate before publish with rollback of newly created files on failure. Removed unrelated host developer tools from the product version inventory. Branch/PR: feat/lean-runtime-migration / PR #2; code commit 6f72cc8, docs commit 3283e5f. CI #85 passed 34/34 tests, CI #86 passed, Secret scans #197–#200 passed. Live migration and production cutover were not run. | None |
| 2026-12-04 | Runtime tool-catalogue acceptance snapshot | Added full server identity, tool names, descriptions and input schemas to runtime/TOOL-CATALOGUE.json after read-only initialize/tools/list; bound the snapshot to SOURCE-MANIFEST.json by SHA-256, scanned it with Gitleaks, and staged it with the runtime only after acceptance. Branch/PR: feat/lean-runtime-migration / PR #2; commit ba62182. CI #88 passed 34/34 tests; Secret scans #203/#204 passed. Live migration and production cutover were not run. | None |
| 2026-12-04 | Final migration rollback hardening | Extended migration rollback to cover filesystem errors while writing the acceptance snapshot, preserving only pre-existing files and leaving the source/production untouched. Branch/PR: feat/lean-runtime-migration / PR #2; commit fe4f2f2. CI #89 passed 34/34 tests; Secret scans #205/#206 passed. Migration command remains unexecuted. | None |
| 2026-12-04 | Non-mutating migration preflight | Expanded the no-flag migration command to check selector parity, selected module set, Python/uv availability, syntax and Gitleaks in a temporary directory; no runtime files, venv, services or Git commits are created. Branch/PR: feat/lean-runtime-migration / PR #2; commit 87c1f24. CI #91 passed 35/35 tests; Secret scans #209/#210 passed. Production untouched. | None |

| 2026-12-04 | Docker-first deployment requirement and architecture gate | Accepted project-local Compose deployment; audited host-based CLI/systemd/venv mismatch; confirmed mini-PC Docker/Compose read-only health; documented ADR 0006 and blocked migration apply until containerized implementation. Branch feat/lean-runtime-migration / PR #2; docs commit 607e0dcd; Roadmap sync a775e8a0; CI #94 and Secret scans #215/#216 passed. Beads task hl7565c2b-oef created as a hard prerequisite for runtime migration. | None |

For every subsequent user request, append a dated row describing what changed, what was tested, the branch/PR or commit, and whether production was touched.
