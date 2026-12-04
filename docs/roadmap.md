# MCP Lab roadmap

Last updated: 2026-12-04 (UTC+03:00)
Canonical current status and next actions. The former append-only request log is preserved in [roadmap history](history/README.md). Keep this file concise; add a dated summary here for each meaningful engineering request.

## Product outcome

Deliver a portable, self-hosted MCP platform that the owner and friends can install independently on Linux. An operator clones the repository, runs one guided install, supplies their own configuration and credentials, and uses the supported MCP capabilities without access to the developer's Home Lab.

- Docker Compose is the initial deployment substrate.
- Local agents use standard MCP stdio without an OpenAI tunnel.
- The official OpenAI tunnel-client is optional and uses each operator's own Tunnel ID and API key.
- Preserve the canonical 41-tool default profile and 42-tool profile when the optional artifact environment is enrolled.
- Keep the current MCP running until parity, security, clean-install, update, backup/restore, rollback and second-server acceptance all pass.

## Current state

- 2026-12-04: CI #258 and Secret scan #598 passed on `902ab09` after the SDK v2.3.0 grouped-facade/stdio/HTTP probe and the control-plane discovery-before-initialize compatibility test. The probe verifies SDK-default localhost Host validation and rejects `example.invalid:8000`. Both image builds, Compose isolation and candidate-context rejection passed. No product runtime or production service was changed.

- 2026-12-04: The interactive stdio compatibility probe now models a real client: it sends each request, flushes it, and waits for the matching response before sending the next frame. This verifies the control-plane's bare `server/discover` probe returns `METHOD_NOT_FOUND` without terminating the legacy connection, then `initialize`, `notifications/initialized` and `tools/list` succeed. CI `47378196518` and Secret scan `47378196372` passed on `6a07362`; 121 unit tests (1.049 s), 16 pinned SDK 1.30.0 stdio tests and the SDK 2.3.0 grouped-facade/stdio/HTTP checks passed. The HTTP probe uses SDK-default localhost Host validation and rejects `example.invalid:8000`. Both image builds, Compose isolation and candidate-context rejection passed. No product runtime or production service was changed.

- 2026-12-04: CI `47377488204` failed in the new control-plane discovery-before-initialize probe. Root cause: the batched stdio helper emitted the two-character literal `\\n` rather than a newline frame delimiter, so the server received no complete JSON-RPC messages. Corrected the test harness to send actual newline-delimited frames; product runtime and SDK security settings are unchanged. Re-run CI before treating the probe as qualified.

| Area | State | Evidence / constraint |
|---|---|---|
| Repository | Active | `Joka-kun/mcp-lab`; PR #2 remains Draft/open on `feat/lean-runtime-migration`. Last verified code/test head `902ab09` passed CI #258 and Secret scan #598; current head `dd76508` adds image-footprint reporting and independent stage assertions, pending CI #259 / Secret #600. |
| CI / secret scan | Baseline PASS; latest run pending | CI #258 and Secret scan #598 passed on `902ab09` after the SDK v2.3.0 probe and artifact/filesystem audit. Current head `dd76508` adds CI image-size output and explicit independent-download-stage tests; CI #259 and Secret scan #600 are pending. |
| Product foundation | Implemented | Pinned Python 3.12.16 base and official binary artifacts; project-local config/state/secrets, host launcher, CLI, Compose services and read-only runtime verifier. No host Python, uv, Gitleaks or tunnel-client installation is required. |
| Image separation | Implemented | Runtime downloads only tunnel-client. Maintenance downloads only Gitleaks. Migration/candidate images exclude tunnel-client; normal runtime excludes Gitleaks and migration scripts. CI reports uncompressed image sizes; cold-start benchmark waits for the real MCP server import. |
| Performance baseline | Instrumentation added; first measurement pending | CI reports uncompressed runtime and maintenance image sizes. Cold-start and request-latency benchmarks are deferred until the canonical MCP runtime is imported, avoiding misleading measurements of the temporary operator CLI. |
| Runtime source import | HOLD | `runtime/` remains an intentional placeholder. Exact source/deployed parity and dependency-lock admission are unresolved. |
| Portability/security audit | In progress | 38 registrar entries; host-specific paths, IPs, SSH/privileged operations and Docker access require per-capability review and operator configuration. |
| Production cutover | Not started | No runtime source, tunnel, service, router or production configuration has been changed. |

## Hard release gates

1. **Exact source provenance:** recover and independently hash the exact deployed historical `homelab_compose.py` baseline. Current deployed manifest integrity is 56/56, but the selected source snapshot is 55/56. The selected source copy is 17,028 bytes / 434 lines; the deployed copy is 7,294 bytes / 149 lines. Do not overwrite either copy or repin a manifest to make the check pass.
2. **Dependency reproducibility:** the selected runtime input has 30 exact-version entries but no package hashes. Generate a complete Python 3.12 hash-locked application requirements file with a separately pinned, hash-verified build-only toolchain. Keep `pip --require-hashes` and `pip check`; do not weaken them.
3. **Capability portability:** finish the 38-entry audit. Replace developer-specific paths, IPs, usernames and credentials with validated per-install configuration. Separate generic tools from optional network, router, VPS, hardware, project and privileged capability packs.
4. **Security boundary:** no unrestricted root or Docker socket in the core container. Host operations require a separately scoped bridge, least privilege, explicit enrollment, audit and negative authorization tests.
5. **Runtime parity:** import the canonical server without duplicating its tool registry. Prove the exact 41/42-tool `initialize` + `tools/list` contract, schemas and descriptions, then test selected read-only calls and stdio local-agent interoperability.
6. **Operator lifecycle:** prove clean install on a second independent Linux server, restart/reboot, update, backup, restore and rollback. Only then plan side-by-side production cutover with an explicit rollback.

## Architecture rules

- Keep a modular monolith: one canonical MCP server and one source of truth for tool registration and schemas.
- Keep direct binding to the official tunnel-client; do not add another gateway, database, Redis or Kubernetes layer without a measured requirement.
- Make stdio the default local-agent interface. Keep legacy loopback HTTP deferred until actual consumers are inventoried.
- Keep Compose project-local: scoped image names, config, secrets, state, logs and migration staging.
- Keep Gitleaks and migration-only tools out of the default runtime image.
- Split processes or containers only when a real privilege, resource or lifecycle boundary justifies the extra operational cost.
- Preserve source history and provenance. Delete a file only after checking imports, build inputs, tests, docs, operator workflows and rollback references.

## Next actions (priority order)

1. Continue the remaining registrar audit with Docker/Compose and host filesystem/SSH adapters; artifact and file-operation review is recorded in `docs/tool-capability-inventory.md`. Record side effects, privileges, external dependencies and portability requirements before any consolidation.
2. Recover the exact deployed Compose adapter blob from an authoritative Git history or verified backup; compare bytes and behavior before admitting the source snapshot.
3. Build the hash-complete dependency lock with a pinned build-only generator and verify hashes for all supported architectures.
4. Select one low-risk, portable read-only capability pack as the first import slice; add source-bound tests and compare its MCP wire contract before importing broader modules.
5. After the slice is accepted, repeat clean-install and isolation tests on an independent server before expanding the runtime.

## Workspace safety

The Home Lab source checkout is a separate development/qualification workspace, not a dependency of the distributable MCP Lab product. Its current Git worktree has modified `ROADMAP.md` and `WORK_LOG.md`, at least five untracked paths, and eight `PENDING_RECONCILIATION` engineering receipts. Preserve these files and receipts; do not run broad cleanup, reset, clean, deployment or source publication there. The committed Home Lab index is marked `STALE_OR_DIRTY`. Use read-only inspection until the existing receipt and worktree state is reconciled through its native workflow.

## Recent changes

- 2026-12-04 — completed read-only artifact/filesystem and Docker Compose adapter reviews. Recorded conditional imports for artifact quarantine candidates, per-call remote worker source transfer, fixed desktop roots, the legacy path-race distinction, and the source/deployed Compose divergence with the mutating apply boundary. No Home Lab source, production service or host configuration was changed.
- 2026-12-04 — completed a read-only artifact/filesystem audit. Confirmed the base artifact group, conditional quarantine/file-reference imports, and three candidate support modules' live optional import edges. Recorded the per-call worker source transfer, fixed desktop endpoint/root, path-race distinction and pack boundaries. No source was changed or deleted.
- 2026-12-04 — added uncompressed image-size reporting to CI and explicit tests that the runtime and maintenance images cannot consume each other's download stages. First size baseline awaits CI #259; no threshold is set until measurements are stable.
- 2026-12-04 — CI #249 passed after the SDK v2.3.0 HTTP probe's test-only Host allowlist fix (121 unit tests, 16 stdio tests, grouped facade, HTTP, image builds and Compose checks; Secret scan #580 passed). Tightened the probe again to use the SDK's real default `localhost:<port>` DNS-rebinding allowlist and verify an external Host is rejected, rather than configuring a special test-only allowlist; fresh CI pending.
- 2026-12-04 — guarded `migrate-runtime` in the slim runtime image: if the maintenance script is absent, the CLI explains the `install --maintenance` prerequisite instead of attempting a missing subprocess. Added a regression test; CI #246 passed.
- 2026-12-04 — separated Docker download stages: normal runtime fetches only tunnel-client; maintenance fetches only Gitleaks. Removed common-image state-directory creation/chown; host launcher owns project state lifecycle. Candidate build installs dependencies as root and returns to UID 65532 for runtime.
- 2026-12-04 — corrected the Docker stage boundary assertion and restored `/out` creation in the maintenance download stage. CI #236 and Secret scan #552 passed after the fixes.
- 2026-12-04 — audited host maintenance and developer-operation dependencies. The target container has no sudo, Docker CLI or Docker socket; privileged host-admin/developer capabilities remain disabled pending a narrow host-side integration.
- 2026-12-04 — retained direct tunnel-client + Compose; no extra gateway adopted.
- 2026-12-04 — archived the oversized append-only roadmap without deleting its history; this file is now the concise operational status.
- 2026-12-04 — added a reproducible SDK v2.3.0 grouped-facade probe. CI #247 exposed a missing modern per-request envelope on `server/discover`; the probe now supplies it. CI #248 confirmed grouped dispatch, schema validation, no direct-call bypass, `server/discover` over stdio and legacy initialize, then exposed a test-only 421 because Starlette's `testserver` Host was not allowed by the SDK's localhost DNS-rebinding defaults. The fix adds an exact `testserver` allowlist only to the isolated test app; production security defaults remain unchanged. CI rerun pending.

| 2026-12-04 | Fix batched stdio probe framing | CI `47377488204` isolated the failure to the test harness: escaped literal `\\n` prevented JSON-RPC frame delivery. Corrected to actual newline delimiters; CI rerun pending. | None |

| 2026-12-04 | Qualify control-plane discovery before legacy MCP handshake | The probe now uses interactive stdio I/O and waits for each response, proving the unknown bare discovery request does not terminate the connection before legacy initialize and tools/list. CI `47378196518` and Secret scan `47378196372` passed. README and deployment guide now link to this single canonical status instead of duplicating CI facts. | None |
