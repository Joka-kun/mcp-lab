## Current state

- 2026-12-04: CI #327 (run 47394832630) and Secret scan #678 (run 47394832701) passed on head `344f030`. CI passed 144 unit tests, 16 pinned MCP SDK 1.30.0 stdio tests, the SDK 2.3.0 grouped/stdio/HTTP compatibility probe, both image builds, Compose credential isolation, lock regeneration/byte comparison, both Linux wheel probes and candidate-context rejection.
- 2026-12-04: The universal dependency lock is qualified: 42,908 bytes, 30 entries (29 application pins plus Windows-only pywin32), 498 unique SHA-256 hashes, and 29 applicable binary-wheel downloads for each of Linux amd64 and arm64. CI regenerates and byte-compares the committed lock with checksum-pinned uv 0.13.13. The stager verifies the 30-entry source freeze, excludes installer-only pip==24.0, checks the 29-pin application input and product-lock digest, then stages only requirements.lock.
- 2026-12-04: Build-only lock inputs live under /workspace/lock-input, outside the candidate runtime inventory. Candidate and eventual runtime installation use --require-hashes --only-binary=:all: plus pip check. The runtime image defers dependency installation until canonical server.py exists. Real candidate qualification remains blocked by the source/deployed Compose adapter mismatch; no production or Home Lab source was changed.

| Area | State | Evidence / constraint |
|---|---|---|
| Repository | Active | `Joka-kun/mcp-lab`; PR #2 remains Draft/open on `feat/lean-runtime-migration`. Latest verified code/test commit `344f030`; full branch CI #327 and Secret scan #678 passed. |
| CI / secret scan | PASS | CI #327 (`47394832630`) and Secret scan #678 (`47394832701`) passed: 144 unit tests, 16 pinned MCP SDK stdio tests, SDK 2.3.0 grouped-facade/stdio/HTTP probe, both images, Compose credential isolation, lock reproducibility, both Linux wheel probes and candidate-context rejection. |
| Dependency pipeline | PASS | 29 application pins; 30 universal lock entries; 498 unique SHA-256 hashes; 29 binary wheels per Linux architecture; migration stager validates source parity and stages only the product lock. uv remains build-only. |
| Product foundation | Implemented | Pinned Python 3.12.16 base and official binary artifacts; project-local config/state/secrets, host launcher, CLI, Compose services and read-only runtime verifier. No host Python, uv, Gitleaks or tunnel-client installation is required. |
| Image separation | Implemented | Runtime downloads only tunnel-client. Maintenance downloads only Gitleaks. Migration/candidate images exclude tunnel-client; normal runtime excludes Gitleaks and migration scripts. Ordinary install builds runtime only; `install --maintenance` builds the offline maintenance image. |
| Performance baseline | Measured | CI #327 Linux/amd64 uncompressed images: runtime 55,054,170 B (52.50 MiB), maintenance 53,569,132 B (51.09 MiB). Warm pip cache restores 14.16 MB. These are build/test measurements, not product cold-start or request-latency claims. |
| Runtime source import | HOLD | `runtime/` remains an intentional placeholder. Dependency-lock admission is implemented; exact source/deployed parity remains blocked by the historical Compose adapter mismatch (selected source 55/56 vs deployed manifest 56/56). |
| Portability/security audit | In progress | Reviews cover artifact/filesystem, Compose, host-maintenance, AI developer, desktop/VPN, Tyan AIRI, MIDI, My Justice and LLMD packs. The optional file-reference importer still has a missing `stage_batch` dispatcher bridge; keep it disabled. External helper provenance, per-install roots, optional-pack isolation and bounded subprocess behavior remain open. |
| Production cutover | Not started | No runtime source, tunnel, service, router or production configuration has been changed. |

## Hard release gates

1. **Exact source provenance:** recover and independently hash the exact deployed historical `homelab_compose.py` baseline. Current deployed manifest integrity is 56/56, but the selected source snapshot is 55/56. The selected source copy is 17,028 bytes / 434 lines; the deployed copy is 7,294 bytes / 149 lines. Do not overwrite either copy or repin a manifest to make the check pass.
2. **Dependency reproducibility:** qualified at the lock and wheel layer. The committed universal lock is bound to the 29 application pins, excludes installer-only pip==24.0, and has binary-wheel coverage on both Linux architectures. The real candidate and eventual runtime must still pass pip --require-hashes --only-binary=:all: and pip check; keep uv outside product images.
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

- 2026-12-04 — cleanup audit after the artifact-fetcher consolidation found 59 tracked files, including two intentional build/test-only files (`scripts/fetch_pinned_artifact.py` and `tests/test_fetch_pinned_artifact.py`). No tracked cache, bytecode or generated binary artifacts were found; `.dockerignore` remains default-deny. No file was deleted because no tracked item was proven dead across build inputs, tests, migration, docs or rollback references.
- 2026-12-04 — re-read the installed Compose adapter and its pre-2026-12-03 runtime backup. Both are 7,294 bytes / 149 lines and SHA-256 `62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa`. The Home Lab Git-history connector returns commit IDs but not historical blob bytes; exact Git provenance remains HOLD. No Home Lab source or deployed service was changed.
- 2026-12-04 — replaced the build-only curl/apt downloader layer with a Python-standard-library artifact fetcher. It streams HTTPS with bounded retries, verifies the per-architecture SHA-256 before archive inspection, and copies only one regular executable member without extracting archive paths. Runtime and maintenance download stages remain independent; Docker/CI validation pending.
- 2026-12-04 — migration preflight now parses and compiles each staged Python module once, then reuses the cached AST for the 38-entry static registrar check, avoiding a second read/parse of `server.py` and its registrar modules. Added read-count and compile-time syntax regression tests. Fixed the Gitleaks asset URL's shell variable expansion and added a Dockerfile regression test. CI #327 and Secret scan #678 passed; no runtime source or production configuration changed.
- 2026-12-04 — reviewed Tyan AIRI, LLMD, MIDI, My Justice v66/v67/v68 and VPN cleanup. Confirmed optional hardware/admin/remote-helper boundaries, a v6.8 confirmation-description mismatch and a potential shared My Justice SSH helper. No source files were deleted; the retired FCC module remains the only confirmed unshipped runtime file and is already excluded.
- 2026-12-04 — isolated dependency input files under `/workspace/lock-input`, outside `/workspace/runtime`; the candidate directory contains only manifest-listed snapshot files. Added explicit environment paths, binary-only installation and Docker/CI regression checks. CI #311 passed.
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

- 2026-12-04 — committed and qualified the universal hash lock with uv 0.13.13; verified binary wheels on amd64/arm64 and staged only the product lock outside the candidate compiler-input directory. No source/runtime/production changes.
