# Roadmap

**Last updated:** 2026-12-04 (UTC+03:00)
**Update rule:** this is the canonical project status. Every meaningful engineering request updates current status, next actions and the append-only request log before work is handed back.

## Current implementation snapshot

- Active branch: feat/replaceable-runtime-local-agents; parent HEAD before this documentation increment: c7d75de.
- PR #1 remains Draft and is retained as a custom-gateway prototype (78 commits, 39 changed files).
- CI #55 and Secret scan #134 passed on parent HEAD c7d75de. Documentation commit fa54682 passed Secret scans #135/#136; CI #56 passed 75 tests, the isolated SDK POC, compileall and workflow YAML but correctly failed git diff --check on trailing whitespace. The docs-only correction commit 452cae0 passed CI #57 (75 tests, SDK POC, pip check, compileall, workflow YAML and diff check) and Secret scans #137/#138. The SDK POC covers synthetic health/echo tools and does not qualify the existing runtime.
- Independent review selected direct tunnel-client binding to one canonical MCP server as the default architecture.
- The deployment manifest declares /olympus/hermes-data/projects/Home_Lab/source/runtime as the source-of-truth directory. /opt/homelab-ai-dev/runtime is generated and must not be edited in place.
- The actual deployment selector composes source/runtime with seven selected candidate modules, excludes homelab_fcc_temporary.py, and enforces a declared basename collision. Admission must follow that selector, not copy whole directories.
- Source admission remains HOLD: the Home Lab project Git checkout is at bc366c6 on main, with two tracked documentation modifications and five untracked paths; the audit is non-exhaustive and the canonical root is still review-required.
- The source and deployed server.py hashes match, but this is not full runtime parity or live service qualification.
- The Home Lab AI-dev registry has 36 stable projects and no MCP Lab entry; project resolution returned HOLD_PROJECT_RESOLUTION. No Beads task was written into the unrelated Home_Lab project. Until MCP Lab is separately registered, GitHub PRs and this Roadmap remain its task/status record.
- No production tunnel, profile, MCP server, systemd unit, port or router was changed.

## Product completion criteria

- One unified MCP Lab repository owns the canonical MCP server, its tools, tests, configuration and operator CLI.
- ChatGPT connects through the official tunnel-client using Tunnel ID and a local Runtime API Key reference.
- Replacing the MCP server changes only the approved local command/URL binding; the Tunnel ID, Runtime API Key reference and ChatGPT connector remain unchanged.
- Local MCP agents connect directly to the same server through standard stdio or loopback Streamable HTTP.
- The current production tool catalogue is preserved and verified before migration.
- Runtime dependencies, licenses, source provenance, health, rollback and recovery are documented and tested.
- A separate gateway is introduced only if stable public contracts across incompatible backends or concurrent multi-server aggregation is demonstrated as a requirement.

## Phase 0 — Independent baseline and safety

- [x] Inspect the MCP Lab Git tree, PR diff, code, tests, CI and dependency manifests.
- [x] Identify the deployment-manifest source path and generated deployment path; verify the source/deployed server.py SHA-256 match.
- [x] Confirm 38 registrar entries and the conditional 41/42-tool smoke contract from the reviewed runtime baseline.
- [x] Review official tunnel-client transport, channel and request-limit behavior.
- [x] Compare official MCP SDK, ContextForge, MCPJungle, Supergateway and mcp-proxy.
- [x] Record the clean-sheet architecture decision and supersede the unproven gateway-first ADR.
- [ ] Obtain a fresh read-only live service-state and live tools/list check before any runtime cutover.
- [ ] Complete exhaustive source-root, deployment-selector and file-level admission inventory.

## Phase 1 — Source admission and runtime consolidation

- [ ] Accept the canonical source root and owner-approved import scope after exhaustive audit.
- [ ] Record Git HEAD, modified/staged/untracked files, symlinks, file modes, sizes and SHA-256 values for the exact selected deployment closure.
- [ ] Reconcile the seven selected candidate modules, one excluded module and explicit collision rule against the exact runtime selector.
- [ ] Review license, dependency, secret-scan and test evidence for every admitted path.
- [ ] Import only the smallest complete, clean, tested runtime slice; leave the original source unchanged.
- [ ] Preserve the current tool names, schemas, permissions and read-only behavior.
- [ ] Remove duplicate code only after parity and rollback evidence; no bulk delete/move.

## Phase 2 — Official MCP SDK qualification

- [x] Build an isolated official MCP SDK 2.3.0 POC and verify in-process, stdio and Streamable HTTP with modern protocol 2026-07-28.
- [ ] Compare it against the current production SDK 1.30.0 without upgrading production.
- [ ] Verify initialize, modern discovery, tools/list, tools/call, cancellation and disconnect.
- [ ] Use jsonschema for full JSON Schema validation; remove the partial custom validator from the target path.
- [ ] Run the complete conditional 41/42-tool read-only contract through the candidate.
- [ ] Record dependency lock, license inventory and reproducible test recipe.

## Phase 3 — Thin operator CLI and tunnel integration

- [ ] Use the official tunnel-client CLI as the source of truth.
- [ ] Add a thin setup wrapper accepting only Tunnel ID and Runtime API Key; never collect Organization ID or Admin API Key for normal runtime.
- [ ] Store the key through env/file reference with owner-only permissions; never store the literal key in Git.
- [ ] Generate or validate a native tunnel-client profile without overwriting the active profile.
- [ ] Run doctor, readiness and a read-only MCP handshake before reporting success.
- [ ] Provide status, doctor, server-target selection, local-agent config and rollback commands.
- [ ] Preserve the current-account homelab2 profile and leave the older homelab profile untouched.

## Phase 4 — Local agent interoperability

- [ ] Connect at least two independent MCP clients directly to the canonical server.
- [ ] Verify stdio and loopback Streamable HTTP behavior against the same tool catalogue.
- [ ] Keep local-agent authorization claims honest: shared bearer credentials are not per-agent identity.
- [ ] Implement distinct per-agent permissions only if the identity can be authenticated and bound to the session.
- [ ] Do not add a separate agent-runtime service for simple MCP tool access.

## Phase 5 — Conditional gateway/facade

- [ ] Revisit only if the user requires stable public tool names/schemas across incompatible server implementations or simultaneous multi-server aggregation.
- [ ] If justified, implement a thin in-process facade using official MCP SDK Client/Server APIs.
- [ ] Use complete JSON Schema validation and contract tests.
- [ ] Do not add a database, Redis, UI, container platform or custom JSON-RPC stack without a separate demonstrated requirement.

## Phase 6 — Operations and release qualification

- [ ] Health/readiness and structured, secret-safe logs.
- [ ] Performance baseline at 1, 2, 4 and 8 concurrent clients: p50/p95/p99, errors, timeouts, CPU and RSS.
- [ ] Failure injection: process exit, timeout, cancellation, reconnect and partial response.
- [ ] Backup and rollback rehearsal for server, profile and configuration.
- [ ] Exact tool-catalogue parity through tunnel and local agents.
- [ ] Independent acceptance evidence bound to the exact commit and dependency lock.
- [ ] Production promotion only through a separate approved migration.

## Historical prototype — PR #1

The following work exists and remains useful as a reference, but is not the selected production path:

- SDK-independent tool/backend contracts and route registry.
- Hand-written stdio MCP client/server.
- Partial JSON Schema validation.
- Static principal policy and local-agent stdio wrapper.
- Bounded stdio message/queue/catalogue handling.
- 75 unit tests and CI/secret-scan coverage.

Do not mark these prototype components as production-qualified. Do not merge PR #1 until the new architecture and source-consolidation path are complete.

## Acceptance gates

A task is complete only with:

1. unit tests for valid and invalid inputs;
2. real MCP protocol tests with an independent client;
3. secret-isolation and default-deny negative tests;
4. integration tests against an isolated candidate;
5. exact source/dependency/commit provenance;
6. performance and failure-recovery evidence where relevant;
7. a tested rollback before any live service change.

## Per-request engineering log

| Date | Request / increment | Result | Production impact |
|---|---|---|---|
| 2026-12-04 | Initial repository foundation | Private repository, CI, secret scan, version manifests and modular-monolith direction | None |
| 2026-12-04 | Gateway prototype | Added backend contracts, route registry, custom stdio client/server, CLI, configuration schema and local-agent prototype | None |
| 2026-12-04 | Gateway hardening | Per-tool timeouts, 4 MiB upstream message bound, 32-message response queue, 10,000-tool catalogue limit, backend stream cleanup; CI #47 passed 75 tests and secret scan #118 passed on pre-review HEAD | None |
| 2026-12-04 | Independent clean-sheet review | Inspected repository and PR, deployed runtime hash, tool-surface evidence, tunnel-client limits, official MCP SDK and gateway alternatives. Selected direct binding as default; custom gateway retained as prototype. Identified source-admission HOLD and HTTP-wrapper hardening findings. | None |
| 2026-12-04 | Architecture documentation qualification | Added clean-sheet review, ADR 0004 and updated README, architecture, runtime baseline, local-agent and tunnel setup docs. CI #48 passed 75 tests and repository checks; secret scan #120 passed on commit 88d24a1. | None |
| 2026-12-04 | Official MCP SDK v2.3.0 POC | CI #50 passed 75 unit tests and the isolated SDK POC over in-process, stdio and Streamable HTTP; modern protocol 2026-07-28, tool discovery/schema/calls passed. The full-PR diff check exposed three trailing-whitespace lines in docs. CI #52–#55 then passed 75 tests, the SDK POC, pip check, compileall, YAML and full-PR diff after the fix; secret scan #134 passed on c7d75de. The POC remains synthetic and is not a 41/42-tool runtime qualification. | None |
| 2026-12-04 | Source provenance and admission checkpoint | Identified the manifest-declared Home Lab source path and generated deployment path; verified the source/deployed server.py hash; inspected the seven-module candidate selector, exclusion and collision rule. Current source Git remains dirty (two tracked docs and five untracked paths), the audit is non-exhaustive, and admission remains HOLD. Updated source-admission and runtime-baseline documentation. No source files imported or changed. PR #1 / feat/replaceable-runtime-local-agents, parent c7d75de. | None |
| 2026-12-04 | Documentation whitespace correction | CI #56 passed 75/75 tests, the SDK POC, compileall and YAML; git diff --check found trailing whitespace in documentation. Removed it. CI #57 then passed 75/75 tests, SDK POC, pip check, compileall, workflow YAML and diff check; Secret scans #137/#138 passed on 452cae0. | None |

For every subsequent user request, append a dated row describing what changed, what was tested, the branch/PR or commit, and whether production was touched.
