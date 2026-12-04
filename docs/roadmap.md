## Current state

- 2026-12-04: CI #307 (`47389794209`) and Secret scan #658 (`47389794439`) passed on `e7948d4`. CI passed 132 unit tests, 16 pinned MCP SDK 1.30.0 stdio tests, the SDK 2.3.0 grouped/stdio/HTTP compatibility probe, both image builds, Compose isolation and candidate-context rejection.
- 2026-12-04: The universal dependency lock is qualified: 42,908 bytes, 30 entries (29 application pins plus Windows-only `pywin32`), 498 unique SHA-256 hashes, 29 wheel downloads for each of Linux amd64 and arm64. CI #307 regenerated it with checksum-pinned uv 0.13.13 and byte-compared it with `runtime/requirements.lock`. Migration preflight verifies the exact source freeze, excludes installer-only `pip==24.0`, compares the remaining 29 pins with `runtime/requirements.in`, validates the product lock digest and stages the committed hash lock.
- 2026-12-04: The latest Docker boundary review moved build-only dependency inputs to `/workspace/lock-input`; they no longer occupy the candidate runtime directory. The current commit adds environment-bound paths, a CI image assertion and a regression test. Candidate/runtime installation now requires both hashes and binary wheels. CI validation of this boundary fix is pending.
| Area | State | Evidence / constraint |
|---|---|---|
| Repository | Active | `Joka-kun/mcp-lab`; PR #2 remains Draft/open on `feat/lean-runtime-migration`. Latest head `8865442`; candidate lock-input boundary fix pending CI. |
| CI / secret scan | PASS | CI #307 (`47389794209`) and Secret scan #658 (`47389794439`) passed: 132 unit tests (1.009 s), 16 pinned MCP SDK 1.30.0 stdio tests (0.408 s), SDK 2.3.0 grouped-facade/stdio/HTTP POC, both images, Compose isolation, lock reproducibility and candidate-context rejection. |
| Product foundation | Implemented | Pinned Python 3.12.16 base and official binary artifacts; project-local config/state/secrets, host launcher, CLI, Compose services and read-only runtime verifier. No host Python, uv, Gitleaks or tunnel-client installation is required. |
| Image separation | Implemented | Runtime downloads only tunnel-client. Maintenance downloads only Gitleaks. Migration/candidate images exclude tunnel-client; normal runtime excludes Gitleaks and migration scripts. Ordinary install builds runtime only; `install --maintenance` builds the offline maintenance image. |
| Performance baseline | Measured | CI #307 Linux/amd64 uncompressed images: runtime 55,054,162 B (52.51 MiB), maintenance 53,568,496 B (51.09 MiB). Warm pip cache restores 14.16 MB. These are build/test measurements, not product cold-start or request-latency claims. |
| Runtime source import | HOLD | `runtime/` remains an intentional placeholder. Dependency-lock admission is implemented; exact source/deployed parity remains blocked by the historical Compose adapter mismatch (selected source 55/56 vs deployed manifest 56/56). |
| Portability/security audit | In progress | First focused reviews recorded for artifact/filesystem, Compose, host-maintenance and AI developer packs. The optional file-reference importer has a missing internal `stage_batch` dispatcher bridge and candidate-only dependencies; keep it disabled until admitted and tested. Subprocess output/environment boundaries, per-install roots, optional-pack isolation and external helper contracts remain open. |
| Production cutover | Not started | No runtime source, tunnel, service, router or production configuration has been changed. |

## Hard release gates

1. **Exact source provenance:** recover and independently hash the exact deployed historical `homelab_compose.py` baseline. Current deployed manifest integrity is 56/56, but the selected source snapshot is 55/56. The selected source copy is 17,028 bytes / 434 lines; the deployed copy is 7,294 bytes / 149 lines. Do not overwrite either copy or repin a manifest to make the check pass.
2. **Dependency reproducibility:** qualified. The committed universal lock preserves the 29 source application pins, excludes installer-only pip==24.0, carries SHA-256 hashes and has binary-wheel coverage on both Linux architectures. Candidate installation must still pass pip --require-hashes, --only-binary=:all: and pip check; uv must remain outside product images.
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

1. Recover the exact deployed Compose adapter blob from authoritative Git history or a verified backup. The selected source snapshot is 55/56 against a 56/56 deployed manifest; do not repin either side to hide the mismatch.
2. After source provenance is resolved, build the real candidate image from the exact 56-file snapshot; verify exact inventory, Gitleaks, binary-only hash-checked installation and pip check.
3. Complete the remaining 38-entry capability audit. Before enabling the optional artifact file importer, bridge `stage_batch` internally to `put_batch`, admit candidate-only modules and test quota/expiry/recovery invariants.
4. Select one low-risk, portable read-only capability pack as the first import slice; add source-bound tests and compare its MCP wire contract before importing broader modules.
5. After the slice is accepted, repeat clean-install and isolation tests on an independent server before expanding the runtime.

## Workspace safety

The Home Lab source checkout is a separate development/qualification workspace, not a dependency of the distributable MCP Lab product. Its working tree and engineering receipts were previously observed dirty/stale; preserve them and do not run broad cleanup, reset, clean, deployment or source publication there. Use read-only inspection until its native workflow reconciles the existing receipts.

## Recent changes

- 2026-12-04 — isolated dependency input files under `/workspace/lock-input` rather than `/workspace/runtime`; the candidate directory must contain only manifest-listed snapshot files. Added explicit environment paths, binary-only installation and Docker/CI regression checks. CI pending.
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
