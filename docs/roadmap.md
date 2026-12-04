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

- 2026-12-04: Simplified Docker build stages and Compose defaults. Both download paths now share one curl-only stage; ZIP/TAR extraction uses Python's standard library (`zipfile` and `tarfile` with the data filter) instead of installing separate `unzip` and `tar` packages. Compose now relies on the Dockerfile's canonical WORKDIR/ENTRYPOINT and inherits static container environment defaults from the image; its shared anchor keeps only per-install identity, project name, user and secret references. Secret Scan push events now target `main` while PR, scheduled and manual scans remain, avoiding duplicate feature-branch scans. CI `47380297060` and Secret scan `47380297084` passed on `9f6c1f4`: 123 unit tests, 16 pinned SDK 1.30.0 stdio tests, SDK 2.3.0 grouped-facade/stdio/HTTP probe, both image builds and Compose isolation. Latest uncompressed images are 55,034,938 B runtime and 53,547,430 B maintenance; the final image footprint is effectively unchanged, so the improvement is reduced build-stage/package duplication, not a claimed size reduction.

- 2026-12-04: CI #258 and Secret scan #598 passed on `902ab09` after the SDK v2.3.0 grouped-facade/stdio/HTTP probe and the control-plane discovery-before-initialize compatibility test. The probe verifies SDK-default localhost Host validation and rejects `example.invalid:8000`. Both image builds, Compose isolation and candidate-context rejection passed. No product runtime or production service was changed.

- 2026-12-04: The interactive stdio compatibility probe models a real client and verifies the bare `openai-mcp-discover` probe returns `METHOD_NOT_FOUND` without terminating the legacy connection, then `initialize`, `notifications/initialized` and `tools/list` succeed. CI `47379268664` and Secret scan `47379268749` passed on `dd765080`; 121 unit tests, 16 pinned SDK 1.30.0 stdio tests and the SDK 2.3.0 grouped-facade/stdio/HTTP checks passed. The HTTP probe uses the SDK-default localhost Host validation and rejects `example.invalid:8000`. Both image builds, Compose isolation and candidate-context rejection passed. No product runtime or production service was changed.

- The earlier discovery-probe failures were confined to the synthetic test harness (missing modern envelope, untrusted TestClient Host, then batched stdio framing). The final interactive probe uses the correct modern envelope, SDK-default localhost Host policy and request/response framing; CI #259 passes. Product runtime and SDK security settings were not weakened.

| Area | State | Evidence / constraint |
|---|---|---|
| Repository | Active | `Joka-kun/mcp-lab`; PR #2 remains Draft/open on `feat/lean-runtime-migration`. Latest reviewed head `cdc3baa` passed CI #271 (`47381309055`) and Secret scan #622 (`47381309066`). |
| CI / secret scan | PASS | CI #271 (`47381309055`) and Secret scan #622 (`47381309066`) passed on `cdc3baa`: 123 unit tests, 16 pinned MCP SDK 1.30.0 stdio tests, SDK 2.3.0 grouped-facade/stdio/HTTP POC, both images, Compose isolation and candidate-context rejection. |
| Product foundation | Implemented | Pinned Python 3.12.16 base and official binary artifacts; project-local config/state/secrets, host launcher, CLI, Compose services and read-only runtime verifier. No host Python, uv, Gitleaks or tunnel-client installation is required. |
| Image separation | Implemented | Runtime downloads only tunnel-client. Maintenance downloads only Gitleaks. Migration/candidate images exclude tunnel-client; normal runtime excludes Gitleaks and migration scripts. CI reports uncompressed image sizes; cold-start benchmark waits for the real MCP server import. |
| Performance baseline | Measured | CI #271 measured Linux/amd64 uncompressed Docker sizes: runtime 55,034,943 B (52.49 MiB), maintenance 53,547,432 B (51.07 MiB). Sizes differ by only 5 B / 2 B from CI #268; no meaningful image-size reduction is claimed. Cold-start/request latency wait until the canonical MCP runtime is imported. |
| Runtime source import | HOLD | `runtime/` remains an intentional placeholder. Exact source/deployed parity and dependency-lock admission are unresolved. |
| Portability/security audit | In progress | Artifact, Compose, host-maintenance and AI developer packs reviewed. The AI-dev registrar eagerly loads 90 KB of stage modules and reads external qualification evidence at import; it is not portable to a clean core container. Remaining registrar review and per-install capability configuration are open. |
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

- 2026-12-04 — audited the 220-KB AI developer workflow registrar and its stage modules. Found unconditional stage2/stage3/scoped-router imports and owner-only qualification-file reads at module import, plus fixed project roots and a Docker-socket dependency. Recorded the startup failure and cross-pack `get_project` / `tracked_project_write` couplings; keep the pack disabled and lazy until a small project-identity interface and host integration are qualified.
- 2026-12-04 — CI #271 and Secret scan #622 passed after the AI developer-pack portability audit; 123 unit tests, 16 pinned stdio tests, SDK 2.3.0 POC, both image builds and Compose isolation passed.
- 2026-12-04 — reviewed the AI developer workflow pack: 220 KB main registrar plus stage 2/3, fixed external state/project roots, eager evidence-file reads and Docker host dependency. Recorded ready-made Beads/OpenSpec/Codebase Memory/GitHub replacements and the need for lazy optional-pack loading. No source or production changes.
- 2026-12-04 — completed read-only artifact/filesystem and Docker Compose adapter reviews. Recorded conditional imports for artifact quarantine candidates, per-call remote worker source transfer, fixed desktop roots, the legacy path-race distinction, and the source/deployed Compose divergence with the mutating apply boundary. No Home Lab source, production service or host configuration was changed.
- 2026-12-04 — completed a read-only artifact/filesystem audit. Confirmed the base artifact group, conditional quarantine/file-reference imports, and three candidate support modules' live optional import edges. Recorded the per-call worker source transfer, fixed desktop endpoint/root, path-race distinction and pack boundaries. No source was changed or deleted.
- 2026-12-04 — CI #259 measured uncompressed Linux/amd64 image sizes: runtime 55,034,935 B (52.49 MiB), maintenance 53,547,431 B (51.07 MiB). CI #260 and Secret scan #602 passed on `9f3edb0`. Added explicit tests that runtime and maintenance images cannot consume each other's download stages; no size threshold is set until measurements are stable.
- 2026-12-04 — SDK v2.3.0 synthetic compatibility POC passed CI #259 and Secret scan #600. It verifies the public two-server grouped façade, sync/async calls, schema validation, no direct-call bypass, modern and legacy discovery behavior, and default localhost Host enforcement. The measured v2 dependency set is similar in count and larger in core wheel size; migration is justified only by public API/protocol compatibility, not dependency slimming.
- 2026-12-04 — guarded `migrate-runtime` in the slim runtime image: if the maintenance script is absent, the CLI explains the `install --maintenance` prerequisite instead of attempting a missing subprocess. Added a regression test; CI #246 passed.
- 2026-12-04 — separated Docker download stages: normal runtime fetches only tunnel-client; maintenance fetches only Gitleaks. Removed common-image state-directory creation/chown; host launcher owns project state lifecycle. Candidate build installs dependencies as root and returns to UID 65532 for runtime.
- 2026-12-04 — corrected the Docker stage boundary assertion and restored `/out` creation in the maintenance download stage. CI #236 and Secret scan #552 passed after the fixes.
- 2026-12-04 — audited host maintenance and developer-operation dependencies. The target container has no sudo, Docker CLI or Docker socket; privileged host-admin/developer capabilities remain disabled pending a narrow host-side integration.
- 2026-12-04 — retained direct tunnel-client + Compose; no extra gateway adopted.
- 2026-12-04 — archived the oversized append-only roadmap without deleting its history; this file is now the concise operational status.
- 2026-12-04 — added `scripts/probe_mcp_sdk_v2.py` and an isolated CI step for MCP SDK 2.3.0. The final probe sends the modern protocol envelope, reproduces the bare control-plane probe followed by legacy initialization on one stdio stream, and verifies HTTP with the SDK's default localhost allowlist while rejecting an untrusted Host. CI #259 passed; no production dependency or security setting changed.


| 2026-12-04 | Simplify Docker build graph and Compose defaults | Unified the curl-only download stage, replaced build-only unzip/tar packages with Python stdlib extraction, removed duplicate Compose WORKDIR/ENTRYPOINT/static environment values, and limited push-triggered Secret Scan to main while retaining PR/scheduled/manual coverage. CI `47380297060` and Secret scan `47380297084` passed; 123 unit tests and 16 pinned SDK stdio tests passed. Final image sizes are effectively unchanged; no size reduction claimed. | None |
