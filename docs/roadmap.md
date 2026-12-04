# MCP Lab roadmap

Last updated: 2026-12-04 (UTC+03:00)
Canonical current status and next actions. The former append-only request log is preserved in [Git history](history/README.md). Keep this file concise; add a dated summary for each meaningful engineering request.

## Product outcome

Deliver a portable, self-hosted MCP platform that the owner and friends can install independently on Linux. Each operator clones the repository, runs a guided install, supplies their own configuration and credentials, and uses the supported MCP capabilities without access to the developer's Home Lab.

- Docker Compose is the initial deployment substrate.
- Local agents use standard MCP stdio without an OpenAI tunnel.
- The official OpenAI tunnel-client is optional and uses each operator's own Tunnel ID and API key.
- Preserve the canonical 41-tool default profile and 42-tool profile when the optional artifact environment is enrolled.
- Keep the current MCP running until parity, security, clean-install, update, backup/restore, rollback and second-server acceptance all pass.

## Current state

- 2026-12-04: CI 47386159595 successfully downloaded and SHA-256-verified uv 0.13.13 and compiled the universal hash lock. The cross-platform pip download probe then failed on cffi==2.1.1. PyPI confirms cp312 manylinux2014 wheels exist for x86_64 and aarch64; the issue is that pip's explicit --platform list does not automatically expand to older compatible manylinux tags. The next probe explicitly includes manylinux_2_34, manylinux_2_28, manylinux2014 and manylinux_2_17 for each architecture. Keep the source pin unchanged. The generated lock is available in the CI log but is not yet committed.

- 2026-12-04: First CI run for the new uv lock bootstrap (47385536126) verified the v0.13.13 release archive checksum and extracted the binary, then stopped at an overly strict version-string equality check (the binary includes a platform suffix). Relaxed the check to require the exact v0.13.13 prefix while retaining the verified archive digest. Hash lock generation and amd64/arm64 wheel checks have not yet run; fresh CI pending.

- 2026-12-04: current head `27c2f2b` passed CI #287 and Secret scan #638. CI passed 124 unit tests, 16 pinned MCP SDK 1.30.0 stdio tests, the SDK 2.3.0 grouped-facade/stdio/HTTP POC, both images, Compose isolation and candidate-context rejection. The warm pip cache restored 14.16 MB; observed CI duration was 50 s versus 60 s on the initial cache miss (one comparison, directional only). The read-only source audit found the optional artifact file importer cannot complete staging because its internal `stage_batch` operation is absent from the dispatcher; candidate modules are not in the selected runtime tree. Keep that feature disabled until the adapter, source admission and recovery tests are complete. No Home Lab source or production configuration changed.

- 2026-12-04: Dependency-lock generator reassessed. Select checksum-pinned uv 0.13.13 as a build-only compiler candidate (Linux amd64/arm64 digests recorded in versions/stack.lock.json); supersedes pip-tools 7.7.0 because its pip 26.2.2 minimum couples generation to the base-image pip. The source freeze has 30 exact pins; pip==24.0 is installer tooling, not used by the runtime source, leaving 29 application pins. The 29-pin input and checksum-verifying universal-lock generator are committed; the generated hash lock, both-architecture wheel qualification and migration-stager integration remain pending. uv is not a product runtime dependency.

| Area | State | Evidence / constraint |
|---|---|---|
| Repository | Active | `Joka-kun/mcp-lab`; PR #2 remains Draft/open on `feat/lean-runtime-migration`. Latest head `27c2f2b`; latest code/test commit `25ee3fe`. |
| CI / secret scan | PASS | CI #287 (`47384904370`) and Secret scan #638 (`47384904318`) passed: 124 unit tests (1.981 s), 16 pinned MCP SDK 1.30.0 stdio tests (0.429 s), SDK 2.3.0 grouped-facade/stdio/HTTP POC, both images, Compose isolation and candidate-context rejection. |
| Product foundation | Implemented | Pinned Python 3.12.16 base and official binary artifacts; project-local config/state/secrets, host launcher, CLI, Compose services and read-only runtime verifier. No host Python, uv, Gitleaks or tunnel-client installation is required. |
| Image separation | Implemented | Runtime downloads only tunnel-client. Maintenance downloads only Gitleaks. Migration/candidate images exclude tunnel-client; normal runtime excludes Gitleaks and migration scripts. Ordinary install builds runtime only; `install --maintenance` builds the offline maintenance image. |
| Performance baseline | Measured | CI #287 Linux/amd64 uncompressed images: runtime 55,034,976 B (52.49 MiB), maintenance 53,547,455 B (51.07 MiB). Warm pip cache restores 14.16 MB; CI runs measured 60 s cold (#278), 52 s warm (#285) and 50 s warm (#287), a directional 13–17% CI-time reduction on these runs. No product cold-start or request-latency claim is made. |
| Runtime source import | HOLD | `runtime/` remains an intentional placeholder. Exact source/deployed parity and dependency-lock admission are unresolved. |
| Portability/security audit | In progress | First focused reviews recorded for artifact/filesystem, Compose, host-maintenance and AI developer packs. The optional file-reference importer has a missing internal `stage_batch` dispatcher bridge and candidate-only dependencies; keep it disabled until admitted and tested. Subprocess output/environment boundaries, per-install roots, optional-pack isolation and external helper contracts remain open. |
| Production cutover | Not started | No runtime source, tunnel, service, router or production configuration has been changed. |

## Hard release gates

1. **Exact source provenance:** recover and independently hash the exact deployed historical `homelab_compose.py` baseline. Current deployed manifest integrity is 56/56, but the selected source snapshot is 55/56. The selected source copy is 17,028 bytes / 434 lines; the deployed copy is 7,294 bytes / 149 lines. Do not overwrite either copy or repin a manifest to make the check pass.
2. **Dependency reproducibility:** derive 29 application pins from the 30-entry source freeze (exclude installer-only pip==24.0), generate a pip-compatible hash lock with checksum-pinned uv 0.13.13, and verify wheel/hash coverage on Linux amd64 and arm64. Keep pip --require-hashes and pip check; do not weaken them or put uv in runtime images.
3. **Capability portability:** finish the 38-entry audit. Resolve the optional artifact importer’s private `stage_batch` → `ReservationStore.put_batch` contract, explicitly admit its candidate-only dependencies, and test quotas/recovery before enabling it. Replace developer-specific paths, IPs, usernames and credentials with validated per-install configuration; separate generic tools from optional network, router, VPS, hardware, project and privileged packs.
4. **Security boundary:** no unrestricted root or Docker socket in the core container. Host operations require a separately scoped bridge, least privilege, explicit enrollment, audit and negative authorization tests.
5. **Runtime parity:** import the canonical server without duplicating its tool registry. Prove the exact 41/42-tool `initialize` + `tools/list` contract, schemas and descriptions, then test selected read-only calls and stdio local-agent interoperability.
6. **Operator lifecycle:** prove clean install on a second independent Linux server, restart/reboot, update, backup, restore and rollback. Only then plan side-by-side production cutover with an explicit rollback.

## Architecture rules

- Keep a modular monolith: one canonical MCP server and one source of truth for tool registration and schemas.
- Keep direct binding to the official tunnel-client; do not add another gateway, database, Redis or Kubernetes layer without a measured requirement.
- Make stdio the default local-agent interface. Keep legacy loopback HTTP deferred until actual consumers are inventoried.
- Keep Compose project-local: scoped image names, config, secrets, state, logs and migration staging.
- Keep Gitleaks and migration-only tools out of the default runtime image.
- Load optional registrars lazily; core startup must not read owner-only project state or qualification files.
- Split processes or containers only when a real privilege, resource or lifecycle boundary justifies the extra operational cost.
- Preserve source history and provenance. Delete a file only after checking imports, build inputs, tests, docs, operator workflows and rollback references.

## Next actions (priority order)

1. Continue the 38-entry registrar audit. First-pass reviews cover host filesystem, Docker/Compose, maintenance and artifact paths. Before any artifact file-import enablement, bridge `stage_batch` internally to `put_batch`, admit all required candidate modules and test expired-session recovery/quota cleanup. Then cover remaining project, MIDI, hardware, VPN, backup and candidate-only modules.
2. Recover the exact deployed Compose adapter blob from an authoritative Git history or verified backup; compare bytes and behavior before admitting the source snapshot.
3. Run the new universal uv 0.13.13 generator, review the generated hash lock and verify wheel/hash coverage on both Linux architectures. Then update the migration stager to compare source pins minus pip and copy the committed lock offline.
4. Select one low-risk, portable read-only capability pack as the first import slice; add source-bound tests and compare its MCP wire contract before importing broader modules.
5. After the slice is accepted, repeat clean-install and isolation tests on an independent server before expanding the runtime.

## Workspace safety

The Home Lab source checkout is a separate development/qualification workspace, not a dependency of the distributable MCP Lab product. Its working tree and engineering receipts were previously observed dirty/stale; preserve them and do not run broad cleanup, reset, clean, deployment or source publication there. Use read-only inspection until its native workflow reconciles the existing receipts.

## Recent changes

- 2026-12-04 — CI #287 / Secret scan #638 passed with 124 unit tests, 16 pinned SDK stdio tests, SDK v2.3.0 grouped/stdio/HTTP, both images and Compose isolation. The warm pip cache restored 14.16 MB; observed runs were 60 s cold (#278), 52 s warm (#285) and 50 s warm (#287). Directional CI improvement only; product runtime performance is not yet measured.
- 2026-12-04 — artifact audit found the file-reference importer calls internal `stage_batch`, but the quarantine dispatcher does not bridge it to the reservation store's existing `put_batch`. The candidate support modules are not in the selected runtime tree. Keep the optional importer disabled until the adapter, explicit source admission, and recovery/quota tests pass. Also recorded the legacy artifact finalizer's 24 MiB whole-file assembly and status-root creation side effect.
- 2026-12-04 — source-context audit found no MCP SDK `Context`-annotated functions in the 51 selected runtime files; `SupercedeContext` and `EngineContext` are project-defined types. The SDK v2 grouped facade therefore does not need context forwarding for current-source parity. Any future optional pack using MCP SDK `Context` needs a separately tested bridge.
- 2026-12-04 — audited desktop diagnostics, remote filesystem, SSHFS recovery and VPN backup. Confirmed per-call Base64 worker transfer, fixed desktop/mini roots, lazy dependency on the AI-dev receipt helper, and distinct backup/recovery privileges. Verified the retired FCC temporary runner has zero imports and is already excluded by deployment and migration selectors. No source files were deleted.
- 2026-12-04 — enabled setup-python's pip cache for isolated SDK test environments, keyed by `.github/workflows/ci.yml` and `versions/stack.lock.json`. The 14.16 MB warm cache reduces repeat CI duration by roughly 8–10 s in the observed runs; it adds no runtime dependency and does not change product images.
- 2026-12-04 — simplified Docker build stages and Compose defaults: one curl-only downloader, Python stdlib ZIP/TAR extraction, no separate `unzip`/`tar` packages, shared Compose anchors and image-defined static environment. CI #273 / Secret scan #624 passed.
- 2026-12-04 — measured uncompressed Linux/amd64 images at 52.49 MiB runtime and 51.07 MiB maintenance. Repeated CI builds vary by only a few bytes; no image-size reduction is claimed from the build-graph refactor.
- 2026-12-04 — SDK 2.3.0 synthetic public-API grouped-facade/stdio/HTTP POC passed. Production remains on SDK 1.30.0 until the actual 41/42-tool runtime, context behavior and structured outputs pass equivalent tests.
- 2026-12-04 — audited router, VPS, admin, maintenance, filesystem, artifact, SSHFS, Compose and AI developer capabilities. Found fixed host roots, per-call worker source transfer, oversized generic I/O limits, owner-only eager imports and Docker-socket dependencies. No Home Lab source was changed or deleted.
- 2026-12-04 — removed `--source-root` from the in-container `migrate-runtime` CLI. The host launcher alone chooses and bind-mounts `/source`; container callers cannot redirect read-only qualification to an arbitrary host path. Added a negative parser test; CI #276 passed.
- 2026-12-04 — separated runtime and maintenance images; default runtime excludes Gitleaks and migration scripts, while maintenance/migration images exclude tunnel-client. Added a guarded `migrate-runtime` prerequisite for slim runtime installs.
- 2026-12-04 — condensed the active roadmap and removed the duplicate 95-KB history copy from the current tree. The original snapshot remains available in Git history via `docs/history/README.md`.

- 2026-12-04 — corrected the artifact/filesystem audit and selected checksum-pinned uv 0.13.13 as the build-only lock compiler. Recorded post-capture subprocess output buffering, inherited environment, Docker restart allowlisting, artifact-session cleanup and one-hour import timeout gaps. No source/runtime/production changes; generated lock remains pending.
