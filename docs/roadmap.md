# Roadmap

Last updated: 2026-12-04 (UTC+03:00)
Update rule: this is the canonical project status. Every meaningful engineering request updates current status, next actions and the append-only request log.

## Current status

- 2026-12-04: CI #231 reached the new image-stage contract test and found a test-only false positive: checking for substring `tar` also matched `TARGETARCH`/other identifiers in the tunnel download stage. Narrowed the assertion to the actual tar package-install and extraction commands; no Dockerfile/runtime defect was indicated. CI #236 and Secret Scan #552 PASS for the refined split-stage build.

- 2026-12-04: CI #226 and Secret scan #529 passed for the first runtime/maintenance split: 120 unit tests, 16 pinned SDK stdio tests, native Compose mount boundary, runtime and maintenance image smoke, secret isolation and rejected candidate context. Follow-up refinement now decouples download stages fully: runtime target alone downloads tunnel-client; maintenance target alone downloads Gitleaks; migration/candidate images do not contain tunnel-client. Removed the common-image state-directory/chown layer because the host launcher creates project state and Compose bind-mounts it. Candidate build explicitly returns to root for dependency installation and then drops to UID 65532 in the final candidate image. Fresh CI pending.

- 2026-12-04: audited `homelab_admin.py`, the installed root helper source and FD-pinned helper candidate, `homelab_maintenance.py`, and the Docker access path in `homelab_ai_dev.py`. Confirmed these are not executable in the target MCP Lab container: it has no sudo, no Docker CLI and no Docker socket mount, while the source modules require a root helper or Docker daemon. Recorded the 1-GiB wrapper/read limits, cross-pack `tracked_project_write` dependency, and owner-specific maintenance actions. Decision: no Docker socket or root runtime; introduce a capability manifest and keep host-admin/developer packs disabled until a narrow host-side integration is qualified. Syntax checks passed; candidate tests were not executed. No source, router or production changes.

- 2026-12-04: separated the default runtime image from offline migration tooling. Runtime builds only the tunnel-client download stage and ships `verify_runtime.py`; Gitleaks, `migrate_runtime.py` and `qualify_candidate.py` are confined to the explicit `migration` image. `install` remains runtime-only; `install --maintenance` builds the maintainer image; migrator/stager Compose jobs use it. CI #224 caught and led to correction of the manifest validator's assumption that both component hashes share a Dockerfile line. CI #225 then passed manifest validation, 120 unit tests and 16 pinned MCP SDK stdio tests, but Compose integration found its fixture omitted `MCP_LAB_PROJECT_NAME` and therefore resolved the default `local` image tag. Fixed the fixture to set `mcp-lab-ci`; CI #226 and Secret Scan #529 passed on the next code head. No tracked files deleted because all 51 files still have build, test, operator or provenance roles; shipped runtime is smaller without deleting maintainer sources. Source/dependency admission remains HOLD. No production/runtime changes.

- 2026-12-04: read and syntax-checked four additional source adapters: VPS desktop route, router WAN probe, read-only router bridge and privileged router operations. Found a stale “not registered” header on an actually registered route tool, repeated fixed SSH launch scaffolding, hard-coded per-owner host/key/token/project paths, dormant router worker actions not exposed through current MCP wrappers, and an overwritten action map with unreachable code. Recorded the exact side-effect/confirmation boundaries in `docs/tool-capability-inventory.md`. No source code or production/router operation changed. Current PR head before this documentation update: `1e4fa6c3b1995bb326e5e8dde1dbd591becdc71a0079e3afa5717d3c1c95a85e`; next: continue the remaining registration audit, especially host maintenance, files, Docker/Compose and artifact workers.

- 2026-12-04: first-principles source and alternatives re-check at feature head `a8b777a`. Read the actual 504-line server registration path, the 434-line hardened Compose adapter, deployed adapter and manifest, and the 532-line regression-test source; confirmed 38 ordered registrations and the existing 55/56 source/deployed mismatch remains a hard HOLD. The source also depends on FastMCP private internals and includes host-specific paths/privileged capabilities; full pack-by-pack portability review remains open. Rechecked upstream releases: tunnel-client v0.0.22 (candidate only), ToolHive v0.76.0, MCPHub v1.3.5, Docker MCP Gateway v0.44.3 (prerelease), ContextForge v1.1.2 and MCP reference servers v2.6.0. Decision: retain direct tunnel-client + Compose; no extra gateway. Official filesystem/Git/GitHub servers are narrow optional candidates, not replacements for the multi-host contract. Recorded post-admission removal of migration-only tooling from the default runtime image. CI #218 and Secret scan passed on the reviewed head. No source import, runtime change, service restart or production change.

- 2026-12-04: commit `a8b777a4` passed CI 47370634588 and Secret scan 47370634670. Added `pip check` to the final runtime Docker target, matching candidate qualification; regression test enforces both image paths. Updated pip-tools references to the PyPA docs and recorded the v7.7.0 minimum-pip compatibility gate. This does not resolve the hashless source lock: the 30-version input still needs a separately pinned, hash-verified build-only compiler and a committed hash-complete application lock. No new files/dependencies/services; runtime source and production unchanged.

- 2026-12-04: dependency-lock review at parent head `ce363383` (CI #214 passed on `ba31b42f`; Secret scan #503 passed). Documentation commit `938a7804` passed CI #216 (47370004153) and Secret scan #507 (47370004112). Current PR #2 head `31f65b6` passed CI #217 (47370266273) and Secret scan #509 (47370266272): 117 unit tests, pinned MCP SDK stdio integration, strict first-run help, Compose mount boundary, Linux/amd64 image build and candidate-context rejection. The canonical source input `runtime-requirements.lock.txt` (SHA-256 `5ec9bc6a…54fd11`) has 30 exact-version entries but no `--hash` entries; `scripts/migrate_runtime.py` copies it unchanged into `requirements.lock`, while both candidate and final runtime Docker targets already use pip `--require-hashes`. This is a genuine post-admission build blocker. Re-read confirms no Dockerfile change is needed for hash enforcement; keep the existing checks. Prefer build-only, pinned `pip-tools` with `pip-compile --generate-hashes`; separate `pip==24.0` as installer/tooling rather than application dependency unless the image toolchain explicitly requires it. Both candidate and final runtime targets now run `pip check` after installation; a regression test enforces both paths. The hashless source lock remains a separate build blocker. Source admission remains HOLD on the independently unrecovered historical Compose blob. No runtime source or production system changed. No code or runtime changes; dependency-lock finding and pip-tools decision documented.

- 2026-12-04: code commit `9294b05c` passed CI 47369566529 and Secret scan 47369566537. Regression coverage now proves `env:OPENAI_API_KEY` is removed from local server launch and SDK discovery when selected as the tunnel credential, while an unselected value remains available to the server as a provider credential. Updated `docs/secrets.md` with the exact tunnel-only environment contract and upstream v0.0.20 fallback reference. No new files/dependencies/services; no runtime import or production changes.

- 2026-12-04: documentation follow-up commit `0aae4542` passed CI #211 (47369032597) and Secret scan #497 (47369032662). The baseline recovery snippet uses a unique temporary file only after an exact historical SHA-256 match. No runtime, source, service or production changes.

- 2026-12-04: confirmed help-fix commit `c6aa598c` CI #210 (47368801426) and Secret scan #495 (47368801233) PASS. The migration recovery snippet now writes a unique temporary file only after exact SHA-256 match, avoiding overwrite of a pre-existing `/tmp` file; the updated snippet was retested against a synthetic Git repository. The actual historical Compose blob remains unrecovered; source admission HOLD. No source/runtime/production changes.

- 2026-12-04: CI #208 (47368135783) caught one CLI edge case in the new host-native help path: `--help server run` returned success instead of rejecting trailing arguments. Tightened the POSIX launcher to accept `--help`/`-h` only as a single argument; no-argument help remains side-effect-free. Follow-up CI 47368541762 and Secret scan 47368541695 PASS. Added deterministic, read-only historical blob recovery instructions to `docs/migration.md`; synthetic Git test confirms exact SHA matching before writing a temporary reference file. The recovery snippet has not been run against the actual Home Lab checkout; deployed/source baseline remains HOLD. No new files/dependencies/services; no source or production changes.

- 2026-12-04: confirmed `29228180` CI 47367755781 and Secret scan 47367755892 PASS. Added host-native `--help`/no-argument usage before Docker checks and project-state creation; users can inspect commands before installing Docker/image. Added regression tests asserting no Docker invocation and no `.state`/`.secrets` side effects. New CI pending; no runtime or production changes.

- 2026-12-04: confirmed `292259b4` CI 47366914338 and Secret scan 47366914464 PASS. Clarified source provenance: Home Lab's `SOURCE_MANIFEST.json` is explicitly a historical capture inventory, not current source authority; its old Compose entry `cc70fb…` (4,843 B) is distinct from the current source mirror `28a6b9…` (17,028 B) and deployed file `62daa…` (7,294 B). Updated migration/baseline docs; deployed integrity remains 56/56, source/deployed parity HOLD until the exact historical deployed Git blob is independently retrieved and hashed. No runtime or production changes.

- 2026-12-04: final cleanup audit commit `292259b` passed CI #205 (47366914338) and Secret scan #485 (47366914464). The repository has 51 tracked files (17 code/config); no further safe deletions were found. PR #2 is the only open PR; PR #1 and #13 remain closed with their historical branches retained. Source admission remains HOLD until the exact historical Compose baseline blob is independently recovered and hashed. No new files/dependencies/services; no source or production changes.

- 2026-12-04: current feature head `30e1d6b` passed CI 47366563497 and Secret scan 47366563673. Dockerfile now shares one pinned CA-enabled base across downloads/common; curl/unzip/tar remain only in the download stage, removing duplicate apt refresh/package setup. PR #20 CLI isolation is integrated. Repository tree: 51 tracked files, 17 code/config files; no Gateway implementation, only the superseded ADR history. No further safe file deletions identified: runtime README is an intentional migration placeholder and provenance/ADR documents remain required. Source admission still HOLD pending independent retrieval/hash of the exact 62daa deployed-baseline Git blob; deployed integrity remains 56/56 and selected source 55/56. No new files/dependencies/services; no source or production changes.

- 2026-12-04: PR #20 merged into the feature branch at `d76e93f`; head `22b51a4` passed CI 47365461362 and Secret scan 47365461275. Explicit launcher allowlist rejects unknown commands and global config overrides; `server run`, `server set`, and `verify` share the agent-context guard; stdio and SDK discovery share one tunnel-secret environment filter. PR #1 closed as superseded by ADR 0004/0007; PR #13 closed because bounded Docker logging and direct exec are already integrated, while the optional snapshot export was not justified. Read-only source Git audit confirms `main` HEAD `1542f75`; tracked dirty paths are only `ROADMAP.md` and `WORK_LOG.md`, with five untracked entries. Source syntax check PASS; deployed integrity 56/56, selected source 55/56. The historical pre-update blob has not yet been retrieved and independently hashed; runtime admission remains HOLD. No new files/dependencies/services; no source or production changes.


- 2026-12-04: `0d1b68dc` CI failed at image smoke only because the new assertion incorrectly assumed the upstream pinned Python base image lacks `/bin/bash`; the base already provides it. Dockerfile no longer explicitly requests Bash, which is the intended scoped change. Corrected smoke assertion to require `/bin/sh` only; no runtime behavior or package removal claim. Secret scan passed. Fresh CI pending.

- 2026-12-04: confirmed `ea3056f5` CI 47363371054 and Secret scan 47363370969 PASS. Read source and deployed Compose adapters through approved read-only Home Lab access: source `homelab_compose.py` SHA-256 `28a6b9ca…42f234df` (17,028 bytes, 434 lines); deployed `62daa782…97999aa` (7,294 bytes, 149 lines). The source contains descriptor-pinned paths, no-follow reads and exact-byte snapshots; preserve these protections. Removed unused Bash package from common runtime image; add CI assertion that POSIX sh exists and Bash does not. New CI pending; no source or deployed files changed.

- 2026-12-04: independently checked all 56 deployed Python hashes against unchanged deployment manifest `6cd383f0...`; 56/56 match, exact basename set, zero extra/missing files. Combined with preceding 55/56 source comparison, Compose adapter is the sole known source drift. Re-read desktop source hash and passed syntax check; source Git status timed out, mini-PC canonical source outside allowed read roots. Strict source admission remains HOLD. Record full evidence in current-runtime-baseline.md; consolidate repeated preflight documentation. No new files/dependencies, no source modification or production action. Next: recover independently reviewed exact deployed baseline and qualify hardened adapter separately, capture reference catalogue, then stage/build.

- 2026-12-04: confirmed efac3d1 CI #194 (47363085140) and Secret scan #460 (47363084628) PASS. Recovered independent Home Lab engineering receipts hl7565c2b-tfu and hl7565c2b-018 establishing the exact Compose hash transition 62daa782 → 5b48adb9 → 28a6b9ca, accepted source commits a96bcc0 and 1542f75, passed historical test receipts, and selector transition. Read all 532 lines of the 30-method regression test source; did not rerun it. Chose separate historical compatibility baseline and subsequent hardening candidate; strict parity remains mandatory. Documented recovery via historical Git blob, not copying deployed bytes as independent proof. Ordinary source Git status timed out; historical log available. Simplified candidate verification to validate the independent reference once before launching the server and reuse the normalized catalogue during comparison. No new files/dependencies/services; new CI pending; no source export, staging or production change.

- 2026-12-04: confirmed integrated `efac3d19` CI 47363085140 and Secret scan 47363084628 PASS, including Compose anchor isolation. Earlier `eb338a5` CI cancelled by concurrent update; its Secret scan passed. Simplified source selection to reuse captured runtime bytes for collisions, removed unused migration root argument and selector return, added one-read regression test. Preserved parallel three-way parity diagnostics. Existing 55/56 source hash match and `homelab_compose.py` divergence remain a hard HOLD, no pins changed. No new files/dependencies or production changes; new CI pending.

- 2026-12-04: expanded offline deployment parity diagnostics into one deterministic three-way comparison (source, manifest, deployed bytes). It reports all safe-to-read mismatches, distinguishes their causes by hash equality, validates manifest inventory shape and never opens extra unadmitted files. Tests cover multiple simultaneous differences and malformed manifests; acceptance remains exact equality. Prior source audit reports 55/56 source hashes match deployed manifest; `homelab_compose.py` divergence remains HOLD, not an instruction to delete security improvements or change production. New CI pending; no source admission, service actions or added files/dependencies.

- 2026-12-04: read-only actual source hash audit of all 56 selected modules (50 runtime + six candidate-only) against the unchanged deployed manifest SHA-256 6cd383f0ad6b8205ce18d10ff7f6c989c3d55df8c684248e9be1a6797672517e: 55/56 match; only homelab_compose.py differs. Desktop source 434 lines, SHA-256 28a6b9ca9b7767a710fd59eabdf71ff788d8e536e171c6367ff15faa42f234df; deployed 149 lines, SHA-256 62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa, matches manifest. Read both versions; source adds directory-FD/no-follow reads, exact-byte Compose input snapshots, path/fingerprint checks, and retains four named public handlers. This is source/deployment divergence, not dead code. HOLD admission: choose reviewed baseline with explicit source history and tests; never silently repin or deploy, and do not delete the security checks. Actual byte comparison of all deployed files, Gitleaks and discovery remain pending.

- 2026-12-04: confirmed integrated `3f57a215` CI 47362581001 and Secret scan 47362580914 PASS; superseded `df5895a` CI cancelled, Secret scan passed. Consolidated duplicate migration Compose job/environment and read-only mounts through native YAML anchors; stager adds only the inactive writable directory. Replaced redundant config --quiet CI step with resolved Compose JSON boundary assertions, kept static launcher checks. Preserved parallel image allowlist and manifest-checksum cleanup. No new files/services/dependencies; combined CI pending. No runtime import or production changes.

- 2026-12-04: confirmed `3f57a215` CI 47362581001 and Secret scan 47362580914 PASS. Excluded repo-only manifest validator from Docker context; explicit three runtime scripts remain. Replaced duplicate hardcoded checksum assertions with direct manifest/Dockerfile pin parity validation for base image and both architecture assets, with drift tests. No new files/dependencies/services; new CI pending; live source/runtime and production untouched.

- 2026-12-04: confirmed `746c1c68` CI 47362017970 and Secret scan 47362017625 PASS. Consolidated strict JSON reader across migration and candidate admission; require deployed parity receipt and selector-required candidate module names. Validate independent catalogue report before launching candidate; verify both reports' status/count/format/digest. Added regression tests. New CI pending. Home Lab capability response confirms source outside ordinary read roots, no arbitrary execution; live preflight requires separately authorized operator action. No source/runtime/production changes.

- 2026-12-04: unified tunnel start/restart guard and rejected surplus arguments for all tunnel subcommands. Docker inventory and own-container process inspection failures now abort startup. Added fake-Docker tests (no live service actions), retained no-build, duplicate tunnel and explicit restart semantics. CI pending. No new files/dependencies or production changes.

- 2026-12-04: confirmed integrated `746c1c68` CI 47362017970 and Secret scan 47362017625 PASS, and PR #19 `a45c517f` CI 47361963696 and Secret scan 47361963885 PASS. Integrated exact PR #19 non-roadmap blobs while preserving independent registrar validation and manifest cleanup. Removed redundant `.python-version`, shared strict config binding, SSH onboarding independent from local runtime. Combined CI pending; no source import or production changes.

- 2026-12-04: Confirmed integrated 746c1c6 CI 47362017970 and Secret scan 47362017625 PASS. Working tree has 52 tracked files; removed obsolete pyproject.toml, docs/source-admission.md, versions/actions.lock.json and schemas/stack-lock.schema.json. Product manifest contains five components, no uv. Closed redundant PR #18 and #16 after confirming cleanup, registrar gate and tests are integrated; preserve source/deployed parity and exact SDK catalogue gate. Runtime still contains only its placeholder, source admission and independent baseline capture remain blocking. No production changes.

- 2026-12-04: confirmed integrated `0a563a28` CI 47361297582 and Secret scan 47361297683 PASS, including actual SDK stdio integration. Removed redundant unused stack JSON Schema, moved structural checks into the existing stdlib validator, reject invalid metadata, duplicate JSON keys and inconsistent architecture checksums. Added regression tests; new CI pending. No new files/dependencies/services; runtime and production unchanged.

- 2026-12-04: confirmed integrated cleanup/offline parity at 0a563a28: CI #183 (47361297582) and Secret scan #434 (47361297683) PASS. Reconciled tested PR #16 (CI #170, Secret scan #404) into the same tree: static validation of all 38 literal dynamic registrations during preflight and candidate check, using only Python AST; preserves full catalogue format 2, exact source/deployed hash comparison and shared snapshot writer. Added negative registrar tests and retained candidate tamper tests. No additional file/service/dependency; no source deletion based on direct imports alone. New combined CI pending. Actual source import and runtime qualification remain open.

- 2026-12-04: confirmed `9b28dbdc` CI 47360522629 and Secret scan 47360522472 PASS, including removal of duplicate CI lock. Verified SDK v1.30.0 list_tools signature at upstream tag. Added real two-page stdio integration in disposable CI-only SDK environment, single finite total timeout, always-redacted tunnel key and strict optional config loading. No new production files/dependencies/services; transitive test dependencies are not production locked. New CI pending; no live runtime or tunnel changes.

- 2026-12-04: verified base 9b28dbdc CI #179 (47360522629), Secret scan #426 (47360522472), PR #15 CI #180 (47360540960), Secret scan #428 (47360540944), PR #17 CI #178 (47360389481) and Secret scan #424 (47360389525), all PASS. Consolidated previously qualified offline parity and cleanup into the integration tree: deleted pyproject.toml and docs/source-admission.md, removed uv product entry, preserved updated selector pin and all source admission rules in docs/migration.md, retained canonical workflow YAML pin checks, native logging, agent-only selection, full catalogue v2 and combined regression tests. Combined tree requires fresh CI. No source import, service restart or live configuration changes.

- 2026-12-04: folded the native logging/exec change at d1162aff into the offline parity integration. Individual cleanup PRs #17/#18 and registrar PR #16 passed their earlier CI/secret scans; their newest combined heads need fresh verification. Keep one integration line, no additional service or dependency. No production changes.

- 2026-12-04: verified integration head 378dc06b, CI #175 (47359655171) and Secret scan #416 (47359655123) PASS. Reconciled offline parity PR #15 with current full wire catalogue format 2, agent-only server selection, atomic config/key writes and parallel audits. Retain all independent tests, no new dependency or service. Cleanup PR #17 removes obsolete packaging; #18 consolidates admission documentation; #13 removes duplicate tunnel logging; #16 checks registrar integrity. These are separate pending integration gates, not completed deletions. Current integrated CI pending; no runtime import or production changes.

- 2026-12-04: re-reviewed all 366 lines of the current selector and verified its unchanged seven candidate names, one exclusion and collision selection. Read-only directory/manifest comparison: 51 source Python files, 84 available candidate Python files, 56 selected names, 56 deployed names and 56 manifest entries; zero missing or extra names. Current source and deployed server hashes agree with pin, dependency lock matches pin, both collision hashes match their pinned prefixes. Repinned only the selector to b69e869481ae2dec583b14d26e0b2e206e98af4ce1e935195e93b3b73e960910 after this review; historical old selector bytes were not recovered. No claim of full byte parity, stage, or runtime acceptance: offline direct check must still run. PR #15 contains the integration; CI pending.

- 2026-12-04: CI #165 (47358290975) and Secret scan #391 (47358290980) PASS at a298d97. Reconciled PR #15 with this verified integration head: retained canonical snapshot serialization/readback, source symlink/FIFO checks, default-deny build context and its tests, and added direct offline source/deployed parity. Explicit second read-only mount; no network, old host script or interpreter execution. Legacy selector drift remains HOLD (observed b69e869481ae2dec583b14d26e0b2e206e98af4ce1e935195e93b3b73e960910 vs reviewed 2dfea78bdec5bad9b6fecefda655b13f340197c710f7ec8447c1dccf2a61408c); deployed manifest observed 56 modules and versions 3.12.3/1.30.0/2.14.3. Integrated CI pending; no runtime or host mutation.

- Consolidation PR #17: both cleanup branches combined; CI 47360159756 and Secret scan 47360159815 passed on 72e06165. Resync with concurrent native logging/lifecycle integration d1162aff; fresh combined checks pending. Production unchanged.

- 2026-12-04: removed redundant `versions/actions.lock.json` (three duplicated action references) and Python regex/lock comparison. Workflow YAML is canonical for action pins; existing Ruby YAML validation now checks actual parsed step and reusable-workflow references, full SHA and repeated-reference consistency, with positive/negative fixtures. Local synthetic check passed; full CI pending. Product manifest/compatibility validation retained; Dependabot updates no longer require a second lock edit. No runtime or production change.

- 2026-12-04: confirmed `378dc06b` CI 47359655171 and Secret scan 47359655123 PASS. Removed duplicate tunnel log tee and Python process relay; use direct exec for tunnel and local MCP stdio, Compose init and Docker native rotating local logger. Fixed stale recovery instructions. No new files/dependencies/services; historical log files remain untouched. Engine-managed logs are outside project state; export optional snapshots under .state/logs. New CI pending; no deployment or runtime import.

- 2026-12-04: developer workflow source review: 3,113-line main module plus five supporting modules (4,630 lines total footprint, partial transitive review). Identified native Beads/OpenSpec/codebase-memory/Git responsibilities, historical dispatch and qualification-file dependencies, scoped subprocess and Docker boundary, and a minimal optional pack with explicit engineering acceptance invariants. Defined synthetic vertical slice and measurable comparison in capability inventory; updated ready-made component research. No imported runtime refactor or production change. Next: finish supporting source/consumer review and independent baseline capture before implementing consolidation.

- 2026-12-04: confirmed `f24b114e` CI 47358669424 and Secret scan 47358669165 PASS. Consolidated duplicate config/key file writers, atomic create-only key publication, strict config validation before save, fail-closed optional config reads and nonblocking special-file rejection. Setup validates server executable before changing the key. Added regression tests; new CI pending. Config and key are not a cross-file transaction. No new files/dependencies/services; production untouched.

- 2026-12-04: confirmed CI 47357694161 and Secret scan 47357694184 PASS at `0c05945a` including default-deny Docker context and rejected candidate-build probe. Simplified source admission to one manifest serializer and one snapshot writer for both scanned preflight and inactive staging. Removed the unused external uv/Python probe and duplicate per-file hash bookkeeping; bounded Gitleaks subprocesses and checked exact version. Regression tests assert identical scanned/staged bytes and refusal of changed manifests. New CI pending; no source import or production operations.

- 2026-12-04: read-only canonical source audit completed for five registrar modules; pinned server registration verified. Three 61-line versioned environment adapters repeat SSH execution/validation; consolidate only after admission, retaining operation contracts. Found confirmation-description mismatch, 325-second run deadline, hash-check/reopen gap and privileged adapter output/request bounds. Documented concrete acceptance gates in tool-capability-inventory.md. PR #10/#12 independent CI/secret scans passed; PR #11 changed concurrently, so no overwrite or blind merge. No source/runtime/production mutations.

- 2026-12-04: verified preceding head `5934d20d` CI 47356538152 and Secret scan 47356536692 PASS. Default-deny normal Docker context introduced; CI tests synthetic excluded files and a rejected named candidate build. Migration now rejects dangling candidate and parent directory symlinks, non-regular files without blocking, honors an explicit empty collision allowlist, and handles subprocess timeouts. New CI pending; live source/runtime and production untouched.

- 2026-12-04: confirmed CI #155 (47356027039) and Secret scan #364 (47356027031) PASS at 077a2f95. Tightened host migration argument parsing: unknown arguments, duplicate source options and ambiguous modes fail closed; no migration job is dispatched. Added subprocess tests using a fake Docker executable, including paths with spaces and valid check/stage dispatch. Corrected stale mount and candidate-stage descriptions. New commit CI pending; no runtime, service, tunnel or host changes.

- Architecture cleanup: one explicit Docker runtime build and no implicit Compose build/pull; removed duplicated Compose build defaults and three stale subdirectory README files, consolidated useful content into development/versioning docs. Fixed regression where stager invoked --check rather than --stage; updated regression tests. No runtime promotion or host operations. CI for this change pending.

- Merged PR #9 into the lean branch (`ae2c5c3d`), preserving parallel documentation. PR #9 CI passed 53 tests and actual Compose isolation. Added bounded complete tools/list pagination, catalogue export via CLI and installed-image agent-only verification. New tests and CI pending; independent baseline and real candidate still not captured.

- PR #9 candidate implementation `7d4d6ce9` passed CI (47353681851) and Secret scan (47353681819); actual synthetic Compose isolation step passed. Integrated code with the current lean branch, preserving concurrent documentation. Lean branch CI failure at `80241fd9` was one stale test expecting the old migration command (48/49 passed). Candidate patch corrects it. Integrated commit CI remains pending.
- Separate candidate-build and candidate-verify are implemented. Actual candidate-target build, real runtime import, independent 41/42 baseline capture and parity remain unverified. No production changes.

- Latest previously verified head `ea77b76f`: CI and Secret scan PASS (runs 47352054819 and 47352054821).
- This increment adds actual Compose isolation checks to CI using synthetic tunnel and server secrets, fixes selected server/lock hash comparison, and implements an offline copy-only stager under ignored `.migration/candidate-*` directories. No active runtime or image is replaced. CI and live-source staging for this increment remain pending.
- Phase B implementation exists; execution and qualification remain blocked pending actual candidate build, independent full baseline and portability checks. Source selector parity inside the container remains a live acceptance gate.

- Architecture re-review (2026-12-04): removed all checkout-root bind mounts from CLI/tunnel/agent; previously the agent could read the tunnel secret through `/workspace/.secrets/` despite the read-only mount. Image code is now authoritative. Local agent configuration uses the absolute launcher path, ensuring consistent UID/GID and Compose image identity. Stdio no longer requests an image rebuild; the installed image is required. Added regression tests for explicit mount allowlists and launcher behavior. Current commit CI and live container isolation are unverified; production unchanged.
- Next security acceptance gate: create only synthetic secrets in an isolated checkout, run actual agent as the owner UID, assert `/workspace/.secrets/runtime-api-key` and `/run/secrets/runtime-api-key` are inaccessible, assert `/run/secrets/server/` is accessible, verify image code is not shadowed, and perform local/SSH stdio handshakes. Shared `.state` and tunnel-child trust boundaries need explicit review before third-party distribution.

- Repository: private Joka-kun/mcp-lab.
- Main remains unchanged at 76a7d57.
- New implementation branch: feat/lean-runtime-migration, created directly from main.
- Product PR #2 remains Draft on feat/lean-runtime-migration; implementation snapshot 686323c adds the Docker-first runtime baseline and server-secret isolation. PR #1 remains Draft as the historical Gateway prototype. Temporary validation PRs #3–#7 are closed.
- CI #106 passed on 686323c: 41/41 unit tests, manifest/repository validation, Python compileall, Compose config, linux/amd64 Docker build, non-root UID smoke test, tunnel-client/Gitleaks checks and whitespace validation. Secret scan #240 passed. CI #98–#102 and #105 failures in intermediate drafts were corrected before the current passing run.
- The product topology remains one canonical MCP server + official tunnel-client + thin CLI + standard MCP local-agent access, but deployment is now Docker-first and project-local. The host launcher is Compose-only; all application processes run in containers.
- Server credentials are split from the OpenAI key: .secrets/server.env is injected into CLI/tunnel/agent, .secrets/server/ is mounted read-only for tunnel/agent, and local agents never receive .secrets/runtime-api-key.
- Native tunnel-client flags used by the CLI were checked against the exact upstream v0.0.20 tag (commit c2144b0904980bcbae2636cdca4f4167e9818e0b, matching the installed build); actual local doctor execution remains pending.
- Source deployment selector: source/deployment/deploy_runtime_20261130.sh, SHA-256 2dfea78bdec5bad9b6fecefda655b13f340197c710f7ec8447c1dccf2a61408c.
- The last verified source snapshot contained 51 top-level runtime Python files; one FCC temporary module is explicitly excluded. The migration must repeat selector parity and all pinned hash checks immediately before copying.
- Seven candidate names are in the active selector; one is a reviewed basename collision where the runtime copy wins. Six candidate-only modules are added, yielding 56 Python files.
- server.py SHA-256: bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286.
- Runtime lock SHA-256: 5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11.
- The old host-oriented apply/install/publish path has been removed. The current migrator is read-only and runs inside Docker; it validates selector parity, pinned hashes, toolchain, syntax and Gitleaks in temporary storage. It does not copy runtime files, create .venv, install dependencies, write manifests or publish Git commits.
- The migration has no apply path. The inactive stager creates only new `.migration/candidate-*` directories; no host or project venv is retained. The candidate builder and acceptance/promotion are still pending.
- The explicit --check preflight runs in the pinned migrator container. The source mount is read-only; the migrator has no writable project mount, no secret mount and uses only tmpfs /tmp for temporary checks.
- Local-agent configs now launch a stable `mcp-lab server run` wrapper; changing server.command does not require regenerating agent configuration.
- Server replacement verifies the candidate before saving the new command. SSH stdio requires an explicit remote root, BatchMode and strict host-key checking.
- Host systemd and host install code were removed from the operator CLI. Compose owns tunnel lifecycle. The host launcher checks Docker labels and visible host processes for duplicate or unknown Tunnel IDs; it never stops another container or process.
- Product version inventory was narrowed to MCP Lab runtime and required build/security tooling; unrelated host tools were removed from the product manifest.
- Git publication is intentionally separate from migration. The migrator container has no Git push path; publish only through an explicit GitHub commit/PR action after runtime acceptance.
- This iteration did not re-read the live existing runtime source tree or run migration. The pinned hashes are the last verified source baseline; live selector parity and hash checks remain mandatory at execution time.
- mcp-lab verify performs independent MCP initialize/tools/list over stdio, validates unique names and object input schemas, and prints a deterministic catalogue SHA-256 without calling tools. It runs inside the pinned Docker image after runtime/requirements.lock is admitted; no host venv is used.
- No runtime files have been imported. Docker-first code is implemented and CI-built, but test server qualification and the two-phase copy/acceptance orchestrator are not complete. Migration apply remains blocked; production, tunnel profiles and router remain untouched.
- CI built and smoke-tested linux/amd64. Remaining: qualify the image on the test server without starting a service, then implement the two-phase migration, exact 41/42-tool acceptance and local/SSH stdio handshakes before any tunnel start.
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
10. A friend can deploy an independent installation on a clean supported Linux server using one guided command and only their own credentials.
11. The ChatGPT tunnel is optional; local agents work over standard stdio without the OpenAI Runtime API Key.
12. The full supported tool profile matches the captured 41/42-tool baseline, with every external dependency and missing credential reported clearly.
13. Current HTTP consumers are inventoried before any transport is removed; HTTP remains optional and loopback-only if a required client needs it.
14. Status, diagnostics, update, backup, restore and rollback are tested on an independent installation.
15. License, dependency notices, support matrix and friend-facing documentation are complete before public release.


## Friend-ready product target

MCP Lab is intended to be shared as an independent self-hosted installation, not as a copy of the owner's private infrastructure.

Target first-run command (not implemented yet):

~~~bash
git clone https://github.com/Joka-kun/mcp-lab.git
cd mcp-lab
./bin/mcp-lab install --interactive
~~~

The interactive installer must preflight Docker/Compose and the host, create project-local state and secrets, accept the operator's own Tunnel ID/API Key when ChatGPT connectivity is wanted, build/start only this checkout's Compose project, run tunnel doctor where configured, verify MCP initialize/tools/list and print connection instructions. Current install behavior builds the pinned image only; do not describe the target wizard as available until it is implemented and tested.

Each friend gets their own project directory, Compose identity, secrets, Tunnel ID and Runtime API Key. The product must not depend on the developer's username, paths, hostname, IP, SSH keys, private network, router, developer-specific services or credentials.

The OpenAI tunnel is optional. Local agents use standard stdio and remote agents can use SSH stdio. The existing production runtime's loopback Streamable HTTP consumers must be inventoried before deciding whether that optional transport can be retired; v1 does not publish an MCP port by default.

## Ready-made components review

- Adopted for v1: Docker Engine/Compose, official OpenAI tunnel-client, official MCP SDK after runtime compatibility qualification, Gitleaks and a thin project-local CLI.
- Custom MCP gateway: rejected as the default v1 design after the independent clean-sheet review in PR #1. Keep that branch as research, not a production dependency.
- Parallel generic ToolRegistry/PermissionPolicy packages: removed from the selected branch because they were not wired into the canonical runtime. The real MCP server owns tools/list and schemas; a generated SHA-256-bound catalogue is the compatibility artifact. See [ADR 0007](adr/0007-canonical-runtime-owns-tool-contracts.md).
- Docker MCP Gateway and ToolHive: evaluate only if MCP Lab needs multiple upstream servers or stronger per-server isolation than the current Compose boundaries provide. Do not add both or create a nested gateway.
- IBM ContextForge and agentgateway: reference/future options for multi-user registry, federation or advanced edge policy; not v1 dependencies.
- Full comparison and adoption gates: [ready-made components review](research/ready-made-components.md).

## Phase 0 — Architecture and repository simplification

- [x] Re-check the current main branch, PR #1 and source deployment selector.
- [x] Create a clean implementation branch from main instead of inheriting the gateway prototype.
- [x] Select direct binding to the official tunnel-client as the default.
- [x] Define stdio-first local-agent integration and SSH stdio for another LAN host.
- [x] Pass CI for the minimal CLI, migration and verifier (CI #79 and #80; Secret scans #186 and #188).
- [ ] Review and merge the lean implementation PR separately from PR #1.

## Phase 0.5 — Docker-first project-local deployment (hard gate)
- [x] Record the owner's requirement: the complete MCP Lab application must run in Docker from the selected project folder.
- [x] Audit and remove host .venv, host tunnel-client, ~/.config and user-systemd runtime paths from the operator CLI.
- [x] Confirm Docker Engine and Compose are operational on the test server using read-only checks; existing existing host containers were not modified.
- [x] Add a pinned Dockerfile: Python 3.12.16 candidate base digest, official tunnel-client v0.0.20 and Gitleaks 8.30.1 release checksums for amd64/arm64.
- [x] Add project-root-aware Compose jobs for CLI, tunnel, stdio agent and read-only migrator; use a unique project identity and image tag per checkout.
- [x] Move config, secret, HOME, XDG state and tunnel logs under the selected project folder.
- [x] Separate the OpenAI Runtime API Key from server-only env/file credentials; local agents receive server secrets only and never the OpenAI key.
- [x] Run application containers as non-root with read-only root filesystems, dropped capabilities and no-new-privileges; no Docker socket, host network, privileged mode, host-home mount or published MCP port.
- [x] Add a read-only source mount and containerized preflight with no writable project mounts.
- [x] Replace host systemd lifecycle with project-scoped Compose and a host-side duplicate Tunnel ID guard.
- [x] Add CI Compose validation, linux/amd64 image build, non-root smoke test, tool version checks and local/SSH stdio config tests.
- [ ] Qualify the pinned image and filesystem/UID behaviour on the test server; do not start the tunnel during this check.
- [ ] Build and qualify linux/arm64 image.
- [ ] Implement a separate two-phase copy-only stager and exact MCP runtime acceptance pipeline.
- [ ] Only after all gates pass, prepare a separately approved tunnel cutover and rollback plan.

## Phase 1 — Runtime migration
- [x] Pin the source selector and validate exact source/deployment parity and selected source hashes.
- [x] Validate the selected runtime/candidate module set and explicit exclusions.
- [x] Replace the old host apply path with a read-only preflight in the pinned migrator container.
- [x] Run Python syntax and Gitleaks checks in a temporary directory; the preflight writes no project files.
- [x] Remove host .venv creation, host dependency installation and Git push/publish from the migration script.
- [x] Implement separate offline copy-only staging with source read-only and only `.migration/` writable (implementation; CI/live qualification pending).
- [x] Implement SOURCE-MANIFEST.json with Python and lock byte hashes; preserve pre-existing files (CI/live qualification pending).
- [ ] Rebuild the Docker image with runtime/requirements.lock; install dependencies only during image build.
- [ ] Run read-only MCP initialize/tools/list for the exact 41/42-tool environment, validate schemas and generate TOOL-CATALOGUE.json.
- [ ] Bind TOOL-CATALOGUE.json to SOURCE-MANIFEST.json by SHA-256 and publish through an explicit GitHub PR after acceptance.
- [ ] Test rollback of only the files created by the staging attempt; no production cutover.

## Phase 2 — Operator workflow
- [x] Implement official tunnel-client doctor/run wrappers inside the container.
- [x] Remove host-side systemd lifecycle; Compose owns the project tunnel service.
- [x] Store the Runtime API Key in the project-local .secrets directory; mount it read-only into the tunnel service.
- [x] Inject .secrets/server.env into CLI/tunnel/agent and mount only .secrets/server read-only into local agents.
- [x] Add a host-side Docker metadata and host-process guard for duplicate or unknown Tunnel IDs.
- [x] Scope Compose operations and image tags to the selected checkout.
- [ ] Qualify Compose lifecycle, permissions, logs and duplicate guard on the test server without disturbing existing projects.
- [ ] Run tunnel-client doctor against the configured candidate after runtime acceptance.
- [ ] Run the tunnel with the accepted canonical MCP server and verify connector discovery.
- [ ] Prepare a separate cutover plan and rollback; never start two tunnel-client processes for the same Tunnel ID.
- No automatic tunnel-client or MCP SDK major-version upgrade.

## Phase 3 — Runtime portability and local agents

- [ ] Create a machine-readable per-tool capability map for all 38 registrar modules and the 41/42 live tool surface: pack, schema, dependencies, credentials, paths, network targets, privileges, timeout and readiness.
- [ ] Classify capabilities into core operations, infrastructure, artifacts/projects, domain integrations and developer workflow packs; preserve supported contracts while making personal integrations optional/configurable.
- [ ] Audit every selected source file for absolute paths, host IPs, usernames, environment variables, secrets, subprocess/SSH use, Docker socket access and state roots.
- [ ] Replace developer-specific endpoints, usernames, project IDs and paths with validated per-install configuration; never ship the owner's defaults.
- [ ] Isolate Docker/host administration behind a narrowly scoped optional helper; do not mount /var/run/docker.sock or host root into the core container.
- [ ] Preserve default-deny behavior for privileged operations and add negative authorization tests.
- [ ] Keep MCP SDK 1.30.0 pinned until the actual imported grouped runtime passes the full 41/42-tool contract; synthetic SDK v2 tests do not qualify it.
- [ ] Inventory actual consumers of the legacy loopback Streamable HTTP transport; retain an optional loopback adapter only if a required client needs it.
- [ ] Test MCP stdio with two independent local clients.
- [ ] Test SSH stdio from the desktop to the test server.
- [ ] Verify tools/list parity and read-only calls.
- [ ] Re-register project identities and rebuild indexes after the move, as requested.

**Preliminary finding (2026-12-04):** the complete server.py and a bounded first-pass scan of all 38 registrar modules found personal IPs/SSH targets, absolute home-directory paths, domain-specific project workflow/audio/NPU/accelerator/hardware/VPN/VPS integrations and a large private infrastructure control-plane module that accesses the Docker socket. This is a portability/security gate, not permission to bulk-copy and run the modules unchanged.

## Phase 4 — Production cutover

- [ ] Prepare a separate cutover plan for the new server command and tunnel-client process.
- [ ] Confirm the old tunnel-client process is stopped before starting the same Tunnel ID from MCP Lab.
- [ ] Verify doctor, readiness, MCP discovery and read-only tool calls.
- [ ] Rehearse rollback to the previous server command and profile.
- [ ] Only then promote the new service; do not change router configuration as part of this migration.


## Phase 5 — Independent operator release

- [ ] Define and test the initial supported OS/architecture matrix; do not advertise arm64 until an image build and runtime test pass.
- [ ] Implement one guided install command that performs preflight, local configuration, secret setup, image build, optional tunnel doctor/start and MCP readiness verification.
- [ ] Add an explicit capability/readiness report for all tools, including missing credentials and optional dependencies.
- [ ] Test a fresh installation on a second independent server/account with no access to the developer's private infrastructure.
- [ ] Test restart/reboot, update from the previous release, backup, restore and rollback.
- [ ] Finish quick-start, configuration, troubleshooting, security and recovery documentation.
- [ ] Complete dependency/license/third-party notice review before making the repository public or distributing a release.
- [ ] Publish immutable versioned artifacts and a clear support policy.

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

Historical rows below describe intermediate prototypes. The host apply/publish path and earlier runtime-catalogue staging prototype were subsequently removed; the current inactive-staging status above is authoritative.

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
| 2026-12-04 | tunnel-client v0.0.20 compatibility review | Verified that the exact installed upstream tag/commit supports the CLI's native Tunnel ID, API-key reference and MCP command flags for both doctor and run. The test server binary has not yet been executed through the new wrapper; that live check remains pending. | None |
| 2026-12-04 | PR #2 audit and migration publisher hardening | Audited the live PR/CI state, fixed the commit-created/push-failed retry gap, and added a local bare-remote regression test. CI #80 and Secret scan #188 passed. Systemd environment, complete single-instance detection, verify-before-switch, live source recheck and runtime import remain open. | None |
| 2026-12-04 | Second architecture review before migration | Reworked stable local-agent wrapper, verify-before-switch, SSH validation and host-key policy, systemd absolute executable paths and file-key policy, process-level duplicate-tunnel guard, and MCP 41/42 initialize/tools/list gate before publish with rollback of newly created files on failure. Removed unrelated host developer tools from the product version inventory. Branch/PR: feat/lean-runtime-migration / PR #2; code commit 6f72cc8, docs commit 3283e5f. CI #85 passed 34/34 tests, CI #86 passed, Secret scans #197–#200 passed. Live migration and production cutover were not run. | None |
| 2026-12-04 | Runtime tool-catalogue acceptance prototype (superseded) | An earlier prototype generated a catalogue snapshot and staged it with the runtime. That apply path and its generated artifacts were later removed during the Docker-first reset; the current tree contains no imported server.py, SOURCE-MANIFEST or TOOL-CATALOGUE. Reimplementation belongs in the separate two-phase container pipeline. | None |
| 2026-12-04 | Earlier migration rollback prototype (superseded) | Added rollback for a prior host-oriented apply path. That path was removed; the current migrator is read-only and has no apply entrypoint. A new rollback contract is required for the future copy-only Docker stager. | None |
| 2026-12-04 | Non-mutating migration preflight | Expanded the no-flag migration command to check selector parity, selected module set, Python/uv availability, syntax and Gitleaks in a temporary directory; no runtime files, venv, services or Git commits are created. Branch/PR: feat/lean-runtime-migration / PR #2; commit 87c1f24. CI #91 passed 35/35 tests; Secret scans #209/#210 passed. Production untouched. | None |

| 2026-12-04 | Docker-first deployment requirement and architecture gate | Accepted project-local Compose deployment; audited host-based CLI/systemd/venv mismatch; confirmed test server Docker/Compose read-only health; documented ADR 0006 and blocked migration apply until containerized implementation. Branch feat/lean-runtime-migration / PR #2; docs commit 607e0dcd; Roadmap sync a775e8a0; CI #94 and Secret scans #215/#216 passed. Beads task hl7565c2b-oef created as a hard prerequisite for runtime migration. | None |

For every subsequent user request, append a dated row describing what changed, what was tested, the branch/PR or commit, and whether production was touched.

| 2026-12-04 | Docker-first container baseline and secret isolation | Added pinned Dockerfile and checksummed tunnel-client/Gitleaks assets; project-scoped Compose services/image tag; shell-only launcher; project-local state and split OpenAI/server secrets; non-root/read-only boundaries; host duplicate Tunnel ID guard; read-only migrator with no writable project mount. CI #106 passed 41/41 tests and linux/amd64 image build/smoke; Secret scan #240 passed. Beads Docker task hl7565c2b-oef is in progress; two-phase migration task hl7565c2b-eew blocks apply. Mini-PC deployment and production cutover not run. | None |

| 2026-12-04 | Friend-ready product goal and ready-made component review | Owner clarified that MCP Lab must be a complete independent self-hosted product for friends. Added product vision and upstream component review; aligned acceptance with the selected Docker-first direct tunnel-client architecture. No source runtime, Docker services, tunnel or router changed. Branch feat/lean-runtime-migration / PR #2. | None |

| 2026-12-04 | Read-only portability scan of current MCP source | Reviewed the complete server.py and first-pass source of all 38 registrar modules. Found hardcoded mini/desktop/router/VPS addresses, absolute home-directory paths, SSH/privileged operations, domain-specific project workflow/audio/NPU/accelerator/hardware/VPN modules and a 3,113-line private infrastructure control-plane module that accesses /var/run/docker.sock. This source is not yet friend-portable. Added a preliminary risk inventory to current-runtime-baseline.md and a provisional capability-pack model to product-vision.md. No source copy, runtime/service/tunnel/router change. | None |

## 2026-12-04 — architectural reassessment increment

- Compared the actual Compose, Dockerfile, CLI, configuration and tests against the documented isolation model; corrected the checkout-wide mount and inconsistent local-agent entrypoint.
- Existing Docker Compose and official MCP SDK remain preferred; no extra gateway or dependency introduced. Upstream: https://docs.docker.com/engine/storage/bind-mounts/ and https://docs.docker.com/compose/how-tos/use-secrets/.
- Pending: current commit CI, synthetic Docker isolation test, two-phase runtime staging and exact catalogue parity, independent installation and rollback. No runtime import or production changes in this increment.

## 2026-12-04 — runtime admission and isolation increment

- Added real Compose mount/credential tests to CI; synthetic fixtures only, no tunnel process started.
- Fixed selected server and lock identity verification and added inactive staging, exact byte manifest and failure cleanup tests. Stager uses no network, no secrets and no active runtime write mount.
- Next: CI evidence, live selector/preflight compatibility, independent candidate build and catalogue acceptance. No runtime imported from private infrastructure and no production operations performed.
- Follow-up: check/stage now require the previously installed image instead of implicitly rebuilding its tag; synchronized README and roadmap and linked the concurrent capability inventory.

| 2026-12-04 | Generalize maintainer migration and remove private deployment assumptions | Renamed the maintainer command/script to migrate-runtime, kept host source paths on the host launcher and passed only the container mount path into the migrator, replaced personal SSH/IP/path test fixtures with generic values, and scrubbed owner-specific names/paths from friend-facing docs. Added a generic capability inventory and linked it from product vision. No runtime source, tunnel, service or router changes. CI qualification pending on the updated branch head. | None |

## 2026-12-04 — reconcile independent candidate qualification

- Verified PR #9 CI and secret scan; actual Compose synthetic isolation test passed. Reconciled the candidate implementation with concurrent lean branch documentation, corrected stale command regression and preserved both parent histories. Integrated CI and real candidate build remain pending. No runtime source, host services or production tunnel changed.

| 2026-12-04 | CI-driven migration command correction | CI #141 caught one stale Docker contract assertion after the command rename. Updated the assertion and fixed the host launcher to consume the host source path, mount it read-only at /source, and pass only --check into the container. The host path is no longer forwarded as a container argv path. Re-run pending; no runtime/host services touched. | None |

## 2026-12-04 — reference catalogue export

- Implemented complete paginated discovery with repeat/page/tool limits and CLI full-catalogue export using installed image, agent secret boundary and no implicit build. Added pagination and CLI regression tests. No real runtime, tunnel, or host service changed.

| 2026-12-04 | Canonical runtime contract decision | Recorded ADR 0007: no parallel executable tool registry or disconnected policy package; capture actual tools/list as the compatibility catalogue and enforce privileged boundaries in the real execution path. | None |

## 2026-12-04 — simplify build ownership and remove stale documentation

- Consolidated build ownership in Dockerfile and explicit install; normal services reuse one local image. Removed stale CLI/tests/version READMEs and folded nonredundant guidance into current docs. Corrected misleading source-admission instructions and stager mode. Tests added/updated; qualification pending. No source/runtime/tunnel/router or host service mutation.

| 2026-12-04 | Friend-facing documentation and release hygiene | Generalized examples and maintainer references across docs/tests, marked source admission as maintainer-only, added ADR 0007 for one canonical tool registry, and completed a 38-entry functional capability inventory. Manual scan of 34 docs/tests/tooling files found no private host paths/IPs/project names in friend-facing docs; 13-doc relative-link check found zero broken links. CI #153 passed 58 tests and Docker/Compose smoke; Secret scan #360 passed. | None |

| 2026-12-04 | Final docs-only qualification | Latest PR head CI #155 passed 58 unit tests, manifest/compile checks, Compose contract, linux/amd64 image build, non-root/secret-isolation smoke, workflow YAML and whitespace. Secret scan #360 passed. No source runtime import, live service, tunnel or router change. PR #2 remains Draft until source portability and 41/42-tool acceptance gates pass. | None |

## 2026-12-04 — migration command safety and architecture reconciliation

- Raw evidence: launcher, Compose file, candidate qualifier, Docker contract tests and current-head CI records. The existing direct MCP design remains preferred; the reviewed gateways would duplicate it. No new dependency or service introduced.
- Next: qualify the independently captured reference catalogue and real staged candidate, then test portable configuration and clean independent deployment. Do not promote or start a tunnel before acceptance.

| 2026-12-04 | Clean-sheet product portability audit | Reviewed actual main and PR #2 trees, Compose, Dockerfile, launcher, CLI and candidate verifier. Removed the private 41/42-count restriction from generic verification; kept exact legacy catalogue acceptance in the isolated migration qualifier. Added CLI forwarding and invalid-count regression tests, updated local-agent documentation. Previous head CI and secret scan confirmed successful; integration branch CI pending. Remaining blockers: imported runtime absent, candidate promotion and portable capability implementation pending, server binding verification must be isolated from tunnel credentials. No live migration, deployment or host mutation. | None |

## 2026-12-04 — minimize Docker build input and harden source admission

- Replaced broad denylist with explicit Docker input allowlist; no new dependencies or services. Added real build-time negative tests for secret-shaped files and unadmitted named candidate contexts, plus migration regression tests. Retained all essential source files, lock/manifest and runtime placeholder. Live source qualification and independent reference capture remain open. No production changes.

- Follow-up: keep Docker context exceptions file-specific, not directory-wide, because matching parent directories can re-include their contents. CI synthetic file checks must pass before qualification. See https://docs.docker.com/build/concepts/context/.

| 2026-12-04 | Focused source portability and parallel PR review | Five complete registrar reads; three near-duplicate versioned adapters, confirmation mismatch, helper and subprocess boundaries identified. Documented consolidation and negative tests; preserve concurrent verifier changes. Runtime import still pending. | No production change |

## 2026-12-04 — unify migration snapshot contract

- One payload/manifest contract and one snapshot writer; retain exact byte and source checkpoints, candidate isolation, scan and qualification gates. No new files, dependencies or services. Tests cover identical scanned/staged content, changed manifest rejection and interpreter validation. Next: CI and independent source/candidate qualification. Live source remains unqualified.

| 2026-12-04 | Isolate server selection and unblock independent server-only setup | Reused the agent Compose job for server set; rejected candidate verification in the tunnel-credential CLI context; allowed initial alternative binding without an imported default server. Added three regression checks and documented trusted candidate requirements. No new services, dependencies or files. Base CI 47357694161 and secret scan 47357694184 passed; this change awaits CI. Live runtime import, catalogue parity, clean installation and promotion remain open. No production changes. | None |

| 2026-12-04 | Integrate agent-bound server selection | PR #14 merged (45f4591) after CI 47358405785 and Secret scan 47358405731 passed. Candidate verification now reuses the agent service without the tunnel key mount; initial alternate server binding supported. Discovery is not an untrusted code sandbox or functional acceptance. PR #11 catalogue consolidation and PR #13 native logging require reconciliation; PR #15 source parity remains pending, no runtime admission or cutover. No production changes. | None |

| 2026-12-04 | Reconcile full SDK wire catalogue with current runtime branch | Preserve PR #14 integration, source migration improvements and canonical history. Full SDK serialization is preferred to manual field duplication (PR #10). Retain general count range and exact legacy migration gate; require independently recaptured format-2 baseline. Integrated CI not yet verified; no runtime or production changes. | None |

## 2026-12-04 — simplify private configuration persistence

- One atomic writer for both config and key files; initial key creation uses a no-clobber hard link in the same directory. Reject invalid config before writing, broken symlinks, special files and non-integer schema versions. Validate server before secret side effects. Preserve current CLI and independent local-agent path. New CI pending; no runtime source or production changes.

| 2026-12-04 | Developer workflow architecture review | Source-based decomposition of 6 files, native tool ownership, historical compatibility candidates, bounded execution, clean-install and negative acceptance tests. Updated existing capability inventory and alternatives research. No code removal or performance claim. | No production change |

## 2026-12-04 — native process/log lifecycle

- Replaced custom subprocess relay and duplicate persistent tunnel log with native process exec and Docker local logging (10m × 3). Removed unreachable tunnel run extra-flag parser; retain configured loopback health listener. Tests cover exec argv and bounded logging; actual live tunnel lifecycle remains unqualified. Source: https://docs.docker.com/engine/logging/drivers/local/. No production changes.

| 2026-12-04 | Remove duplicate CI action lock | Delete one redundant tracked file; replace regex and duplicated pin data with parsed-workflow validation using existing Ruby; retain full SHA and consistency checks. Synthetic fixture validation passed; full CI pending. | No production change |

## 2026-12-04 — integrated cleanup and offline qualification

## 2026-12-04 — reconcile runtime migration with latest integrated product contracts
- Preserve agent-only replacement verification and SDK full catalogue format 2 while integrating the offline source/deployed parity gate. No second implementation, no host execution. Current source pin has been reviewed; full byte parity, stage/build and independent reference capture remain mandatory.
- File cleanup: existing PRs #17/#18 own the overlapping packaging/document deletions; do not create duplicate removal branches. Reconcile only after their CI and link/reference checks. Next: integrate PR #15 and run actual migration preflight on an isolated checkout before any import; review optional legacy modules only against admitted runtime.
## 2026-12-04 — remove obsolete host packaging layer
- Audited Dockerfile, build-context allowlist, CLI/launcher, migration and verification scripts, workflows, tests and component inventory. Root pyproject.toml contained only metadata, empty dependencies and an unused uv pin; no package build/install consumes it. Removed the file, its Docker COPY and allowlist entry, and the obsolete uv product component. Runtime dependencies remain owned by the admitted requirements.lock and pip --require-hashes; Python version pin retained. Added regression checks and updated versioning documentation. No new files or dependencies.
- Previous PR #16 CI 47358827465 and Secret scan 47358827451 passed; PR #13 CI passed. PR #15 addresses source parity independently and still requires reviewed selector identity. Next: reconcile outstanding PRs, qualify exact source and import; then consolidate proven duplicate runtime adapters. No source, tunnel, service or production changes.
- Synced with concurrent configuration/credential transaction improvements at 0ebcb77d; preserved existing history and tests.
| 2026-12-04 | Consolidate migration documentation and catalogue implementation | PR #11 merged (ef168bc) after CI 47358738994 and Secret scan 47358739059 passed; redundant PR #10 closed. Consolidated source-admission policy, exact selection, reviewed pins and exclusions into docs/migration.md; removed duplicate docs/source-admission.md and redirected the runtime placeholder link. CONTRIBUTING now links to canonical development checks. Historical ADRs, runtime placeholder and acceptance gates retained. Cleanup CI pending; no source runtime or production changes. | None |
## 2026-12-04 — consolidate cleanup branches
- Combine previously tested PR #17 (obsolete host packaging) and PR #18 (duplicate migration documentation) in the existing cleanup branch instead of creating another PR. Preserve concurrent capability inventory and ready-made component research from 378dc06b; no history rewriting. PR #17 CI 47359418766 and Secret scan 47359418833 passed at a507f37d; PR #18 CI and secret scan passed at f6a4a2c7. Combined CI pending. PR #11 merged, duplicate #10 closed. Do not mark the combined cleanup accepted until its own CI passes. No runtime import, live tunnel or production changes.
- Synced native logging/lifecycle changes from d1162aff, preserving tests and documentation; CI and Secret scan passed on combined predecessor 72e06165 before this sync. No new PR.

- Next: verify combined CI, finish registrar integrity gate, execute actual source/deployed parity and independently capture catalogue before staging; keep the selected runtime immutable until admission.

## 2026-12-04 — verify official MCP SDK boundary
- Exercise real pinned SDK and raw synthetic stdio fixture without another server implementation in production; retain complete catalogue, zero tool calls and credential-redaction tests. Simplify timeout handling and reuse optional config loader. Next: verify CI, then independently capture real source catalogue and qualify candidate. No runtime promotion.

- Preserved concurrent verifier/CI changes from 57ba199 during final integration; new combined CI required.

## 2026-12-04 — validate dynamic registrar closure before source admission

- One static validator reused by both migration and candidate build. Reject missing module, missing definition, duplicate entries and nonliteral/incorrect table without running legacy imports. Scope is the pinned legacy snapshot; do not constrain unrelated replacement MCP servers. Preserve deployed audit and prior cleanup. Next: verify combined CI, run real source/deployed byte comparison and capture independent discovery baseline; then remove dead code with indirect-consumer and behavior tests. Production untouched.

## 2026-12-04 — eliminate unused manifest schema

- Removed `schemas/stack-lock.schema.json`; the previous validator only inspected its dialect header, not its constraints. Keep one executable manifest contract, preserve required metadata and add malformed-input regression tests. Next: CI and real source qualification. No production changes.

| 2026-12-04 | Consolidate verified cleanup and registrar integrity | Confirmed integrated 746c1c6 CI 47362017970 and Secret scan 47362017625 PASS. Working tree has 52 tracked files; removed obsolete pyproject.toml, docs/source-admission.md, versions/actions.lock.json and schemas/stack-lock.schema.json. Product manifest contains five components, no uv. Closed redundant PR #18 and #16 after confirming cleanup, registrar gate and tests are integrated; preserve source/deployed parity and exact SDK catalogue gate. Runtime still contains only its placeholder, source admission and independent baseline capture remain blocking. No production changes. | None |

| 2026-12-04 | Integrate verified PR #19 | Preserve parallel manifest and registrar improvements; integrate qualified binding/SSH changes and remove redundant Python hint. Combined CI pending. | No production change |

| 2026-12-04 | Unify tunnel lifecycle | One shared start/restart path, fail closed on Docker inventory errors and invalid args, add synthetic regression tests. Host process scan remains best-effort, not a distributed lock. | No production change |

## 2026-12-04 — unify and strengthen admission receipts

- One JSON parser for deployment, snapshot and catalogue; no new dependencies/files/services. Validate baseline before any candidate execution and preserve explicit offline receipt chain. Real source/deployed parity and reference capture remain the next release gates; do not bypass host access restrictions or fabricate evidence.

## 2026-12-04 — prune runtime image inputs and pin duplication

- Keep repo-only checks in CI, not the product image. Compare executable build pins with version evidence instead of maintaining a third copy of SHA-256 values in tests. No change to admitted runtime selection or actual artifact pins. Next: CI and operator-authorized source/deployed qualification.

| 2026-12-04 | Consolidate migration Compose jobs | One shared offline job, shared read-only mounts, explicit stager-only writable mount; native resolved Compose validation in CI. Previous integrated CI and secret scan PASS; new CI pending. | No production change |

## 2026-12-04 — real source versus deployed manifest audit

- 2026-12-04: read-only actual source hash audit of all 56 selected modules (50 runtime + six candidate-only) against the unchanged deployed manifest SHA-256 6cd383f0ad6b8205ce18d10ff7f6c989c3d55df8c684248e9be1a6797672517e: 55/56 match; only homelab_compose.py differs. Desktop source 434 lines, SHA-256 28a6b9ca9b7767a710fd59eabdf71ff788d8e536e171c6367ff15faa42f234df; deployed 149 lines, SHA-256 62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa, matches manifest. Read both versions; source adds directory-FD/no-follow reads, exact-byte Compose input snapshots, path/fingerprint checks, and retains four named public handlers. This is source/deployment divergence, not dead code. HOLD admission: choose reviewed baseline with explicit source history and tests; never silently repin or deploy, and do not delete the security checks. Actual byte comparison of all deployed files, Gitleaks and discovery remain pending.
- Next: inspect the Compose adapter's source history and synthetic tests; establish reviewed baseline without changing production. Prefer native Docker Compose for lifecycle and retain only necessary project/path/authorization controls. Then run offline parity and capture independent catalogue.

## 2026-12-04 — improve source/deployment divergence diagnosis

- Keep a single strict parity gate; classify source/deployment/manifest differences without adding a diagnostic service, script or bypass mode. Regression tests include unexpected FIFO, malformed inventory and simultaneous divergent hashes. Next: review the two Compose adapter versions and prove an independently reviewed baseline; run actual offline parity and discovery. No production changes.

| 2026-12-04 | Simplify source selection | Reuse captured runtime bytes; remove unused migration arguments; preserve parallel three-way mismatch diagnostics and exact parity gate. New CI pending. | No production change |

## 2026-12-04 — reconcile Compose provenance and simplify candidate comparison

- Historical source receipts account for both divergent module and selector; keep security and rollback improvements. Restore a verified historical source blob only into an inactive reference tree, never the canonical source or deployed tree. The reference build, independent full wire catalogue and later hardened candidate are distinct acceptance gates.
- Reuse the validated reference catalogue instead of parsing/canonicalizing it twice. Keep invalid-baseline-before-process-start and changed-schema tests. Next: recover exact historical blob through authorized checkout, run actual offline parity and qualification, then consolidate adapter logic with negative tests. Production untouched.

## 2026-12-04 — independently verify deployed runtime integrity

- Read-only Home Lab audit: 56/56 deployed Python SHA-256 matches and exact inventory; every batch read the same manifest SHA-256 6cd383f0ad6b8205ce18d10ff7f6c989c3d55df8c684248e9be1a6797672517e. Manifest version stamps match; non-atomic audit only. Independently re-read 434-line desktop Compose source and passed syntax validation. Previous 55/56 source comparison establishes the known drift is source-side. Keep hardened adapter, do not overwrite or repin production. Source Git status timed out; cannot run Docker preflight from current read-only connector. Consolidated duplicate migration check documentation and baseline wording without adding files. No runtime import, live tool calls, production changes or behavioral parity claim.

## 2026-12-04 — trim the runtime OS package set

- Removed Bash from the common image: MCP Lab invokes Python and native tunnel/Gitleaks binaries, Dockerfile RUN uses `/bin/sh`, and the host launcher is POSIX sh. Kept CA certificates. CI now asserts `/bin/sh` present and `/bin/bash` absent in the built image. No application behavior, dependencies, services or host runtime changed.

## 2026-12-04 — correct base-image assumption

- Keep the explicit package set minimal, but do not assert that a file is absent when the upstream pinned base image supplies it. CI verifies the POSIX shell contract and Dockerfile package request; it does not claim Bash is absent from the base image. The first run exposed this incorrect assumption; fixed without changing runtime behavior.

| 2026-12-04 | Rebase CLI dispatch and environment isolation onto latest feature head | 2026-12-04: rebased the CLI/agent-isolation proposal onto current feature head 7f28147. Current base CI 47364259910 and Secret scan 47364259697 PASS. Explicit launcher allowlist rejects unknown commands and global config overrides; `server run`, `server set`, and `verify` share the agent-context guard; stdio and SDK discovery share one tunnel-secret environment filter. Added shell and Python regression tests. No new files, dependencies or services. Runtime admission remains HOLD on the independently documented Compose source/deployed mismatch; preserve both versions and the 56/56 deployed integrity receipt. No production changes. Integrated CI pending; no new files/dependencies/services. No production changes. | None |

| 2026-12-04 | Merge CLI isolation and close superseded prototypes | PR #20 merged at d76e93f after CI and Secret scan PASS. PR #1 and #13 closed without deleting branches or history. Update runtime provenance evidence: source root main HEAD 1542f75, dirty only roadmap/work log, five untracked; syntax PASS; historical 62daa blob still requires independent retrieval and hash verification. Preserve 56/56 deployed integrity and 55/56 selected-source HOLD. No source copy or production changes. | None |

## 2026-12-04 — deduplicate Docker OS base setup

- Added one CA-enabled base stage shared by downloads and common runtime. Keep curl/unzip/tar confined to the downloads stage and remove duplicate apt-get refresh/install from common. This preserves one project image and all service boundaries; it is a build-layer simplification, not a measured image-size claim. CI validates stage relationships and builds/smoke-tests the final image.

| 2026-12-04 | Confirm shared Docker base and final tracked-file audit | Feature head 30e1d6b CI 47366563497 and Secret scan 47366563673 PASS. One pinned CA base shared by downloads/common; download tools isolated to downloads stage. 51 tracked files; no gateway implementation or safe additional deletions found. Keep historical ADR, audit evidence and runtime placeholder. Runtime source admission remains HOLD until exact deployed baseline blob is independently recovered and hashed. No production changes. | None |

## 2026-12-04 — verify final cleanup audit

- Confirmed the documentation/audit head `292259b` passes CI #205 and Secret scan #485. Rechecked open PR inventory: only the Docker-first PR #2 remains. Current tree is 51 tracked files; no further safe deletions are justified while the exact runtime source baseline is unresolved. Preserve provenance, ADR history, tests and the intentional runtime placeholder. Source admission remains HOLD; no production changes.

| 2026-12-04 | Verify cleanup audit and active PR inventory | 51 tracked files; no safe additional deletions. Only PR #2 open. CI #205 and Secret scan #485 PASS. | No production change |

## 2026-12-04 — reconcile historical and current source manifests

- Mark the old `SOURCE_MANIFEST.json` entry as historical only, consistent with the source mirror README. Preserve current source and deployed hashes separately; do not silently repin or choose the old capture entry. Clarify that deployed manifest integrity (56/56) is not source/deployed parity (55/56). Keep exact historical blob recovery as a hard admission gate. No source copy, service action or production change.

## 2026-12-04 — make first-run help independent

- Print the POSIX host command reference before Docker preflight or state initialization. No-argument invocation now displays the same help; no image, Docker daemon or secret file is needed to discover usage. Test all three paths with a fake Docker executable and assert zero side effects.

## 2026-12-04 — make help strict and historical baseline recovery reproducible

- Fix `--help` parsing so help is accepted only with no trailing arguments; preserve no-Docker/no-state behavior. CI #208 exposed the case and the next integrated CI will validate the fix.
- Added a no-write-to-source recovery snippet to `docs/migration.md`: search reachable Git history for the exact deployed Compose SHA-256 across both repository-root layouts; only write a temporary reference after a byte-for-byte hash match. Synthetic Git test passed. The Home Lab source checkout has not yet been queried for the blob; admission remains HOLD.

## 2026-12-04 — confirm help fix and safe temporary baseline export

- CI #210 and Secret scan #495 PASS. Updated the documented historical-blob lookup to use a unique temporary output file after the exact Git-content SHA-256 match; synthetic repository test passed. The Home Lab source history has not been searched by this snippet; wait for an operator-provided verified file before source admission. No source or production changes.

| 2026-12-04 | Confirm help fix and unique baseline export | CI #210 and Secret scan #495 PASS; synthetic Git lookup PASS; actual baseline still HOLD. | No production change |

| 2026-12-04 | Validate unique temporary baseline export documentation | CI #211 and Secret scan #497 PASS; source baseline recovery still HOLD pending the authorized checkout. | No production change |

| 2026-12-04 | Qualify OpenAI fallback-key environment boundary | Verify selected `env:OPENAI_API_KEY` is removed from local server launch and SDK discovery, while an unselected value is preserved for server credentials. Document reserved tunnel variables and official fallback. No new files/dependencies/services; production untouched. | None |

## 2026-12-04 — reconcile runtime dependency lock with hash-checking

- Read the canonical source dependency file directly: 30 exact-version entries, 549 bytes, SHA-256 `5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11`, and no `--hash` entries. The pinned migration path copies these bytes unchanged to `requirements.lock`; the candidate and final runtime image targets both enforce pip `--require-hashes`. The imported runtime cannot build until the source input is converted into a complete hash-locked requirements file. Do not remove hash enforcement to make it pass.
- The source input includes `pip==24.0`. Treat pip as installer/build tooling; retain a separate pin only if the image toolchain explicitly requires it. Do not silently include it as an application dependency.
- Prefer the established build-only `pip-tools` generator (`pip-compile --generate-hashes`) with its own pinned, hash-verified toolchain; do not ship pip-tools in the product runtime. Qualify output for Python 3.12 and both amd64/arm64 before candidate build. Research and upstream references recorded in `docs/research/ready-made-components.md`.
- Both Dockerfile targets require hashes. Candidate qualification and the final runtime target now both run `pip check` after dependency installation; `tests/test_docker_contract.py` asserts the consistency gate in both stages. The hashless source input remains the build blocker; do not weaken `--require-hashes`.
- Existing runtime-source admission remains HOLD until the exact historical deployed Compose blob is independently recovered and hashed. No runtime source, host configuration, service or production system changed.
- Next: generate the complete hash lock from the admitted dependency input, separate build-tool pins, verify architecture coverage, then rerun candidate build and offline MCP catalogue acceptance.


## 2026-12-04 — synchronize README and architecture validation summary

- Updated README and architecture summary to the verified PR #2 head `31f65b6`, CI #217 and Secret scan #509.
- Made first-run `./bin/mcp-lab --help` discoverable before installation and recorded the two outstanding runtime build/admission blockers: exact deployed Compose blob recovery and hash-complete dependency lock.
- No code, dependency, runtime or production changes.

## 2026-12-04 — separate runtime and maintenance image contents

- Moved Gitleaks download into a separate Docker build stage reachable only from the `migration` target. The normal `runtime` target now builds only the tunnel-client download stage; tar and the Gitleaks release archive are not fetched during a standard install.
- The common runtime image copies only `verify_runtime.py`, which is required by `server set` and `verify`. Migration selector and candidate qualifier are copied only into the explicit maintenance image; the candidate image inherits the maintenance stage. The runtime image therefore has fewer shipped scripts and no Gitleaks executable.
- Added project-scoped `mcp-lab-migration:<project>` Compose image for migrator/stager. `./bin/mcp-lab install` remains runtime-only; maintainers explicitly run `./bin/mcp-lab install --maintenance` to build both. Migration/candidate commands fail closed with an instruction if the maintenance image is absent; they never build/pull implicitly.
- Added regression coverage for default-vs-maintenance image contents, install build selection, and resolved Compose image identity. CI builds and inspects both images separately.
- File cleanup audit: 51 tracked files; no file deletion is justified yet. Scripts, tests, ADRs and baseline records have live build/test/provenance roles. Runtime image exclusion is safer than deleting maintainer-only source needed for the gated migration.
- No runtime import, source export, production service, tunnel, router or host change. Next: qualify the split on CI, then continue dependency hash-lock generation and per-tool portability review.

## 2026-12-04 — validate component checksums across split build stages

- CI #224 failed before unit tests because `validate_build_pins` assumed each architecture's tunnel-client and Gitleaks hashes appear on the same Dockerfile case line. The split build intentionally places them in different stages. Updated validation to collect each component's own hash across all lines for that architecture and still require exactly one value equal to the stack manifest.
- Corrected the new fake-Docker install test fixture: Python string escapes now generate actual shell newlines and a normal printf newline, rather than literal backslash sequences.
- No production/runtime changes. Rerun full CI and secret scan; then fix any subsequent failures before considering this optimization complete.

## 2026-12-04 — make the resolved Compose test use the real project-scoped image tag

- CI #225 passed manifest validation, 120 unit tests and 16 pinned MCP SDK stdio tests. The native Compose integration assertion failed because the test supplied `--project-name mcp-lab-ci` but omitted the separate `MCP_LAB_PROJECT_NAME` interpolation variable used by the image tag. Real launcher execution exports both. Updated the fixture to set the exact project-name variable and retained the assertion that migrator/stager use `mcp-lab-migration:mcp-lab-ci`.
- Rerun CI and Secret scan. No application or production changes.


## 2026-12-04 — confirm CI and reassess the MCP SDK boundary

- CI #226 and Secret Scan #529 passed after the Compose integration fixture supplied the project-name interpolation used by the launcher. Manifest validation, 120 unit tests, 16 pinned MCP SDK stdio tests and native Compose boundary checks passed.
- Read-only review of the actual source found that only `server.py` imports the old FastMCP namespace or accesses private SDK internals. The 38 registrar modules receive the server object and register tools through it. This makes an SDK migration materially narrower than rewriting the runtime modules.
- Official MCP SDK v2.3.0 supports `server/discover` natively and exposes the public `MCPServer` tool and stdio APIs. FastMCP 3.4.12 remains on SDK v1; FastMCP 4.2.7a3 is a pre-release. The comparison and decision gate are recorded in `docs/research/ready-made-components.md`.
- Preferred next experiment: commit a reproducible CI spike using two in-process MCP SDK v2.3.0 `MCPServer` instances: an unexposed internal registry receives the 38 original registrations; the external server publishes only grouped wrappers; wrappers dispatch through the registry's public `call_tool` API and return `CallToolResult`. The internal registry is not a second process or service, and original tool names do not exist on the public server, preventing direct-call bypass without private tool objects. Verify schema validation, context semantics, error/result conversion, `server/discover`, legacy initialization, stdio, Streamable HTTP and the exact 41/42-tool catalogue before changing any runtime pin. The previous synthetic SDK v2 POC statement has no checked-in reproduction and is not accepted as independent evidence yet.
- Reviewed and recorded SPDX licenses for Gitleaks, MCP Python SDK, tunnel-client, Pydantic and CPython in `versions/stack.lock.json`; CPython's v3.12.16 license file explicitly identifies PSF License Version 2.
- Source admission remains HOLD: 55/56 source/deployed parity and historical Compose provenance are unresolved; the source checkout is not clean. The hashless source dependency input remains a separate build blocker. No runtime source was imported, and no source, tunnel, service, router or production system was changed.


## 2026-12-04 — decouple build downloads and remove redundant image state layer

- Changed `security-downloads` to start directly from the pinned base, install only curl/tar, and fetch only Gitleaks. The normal runtime target depends only on the tunnel-client download stage; the maintenance target depends only on Gitleaks. This removes the accidental tunnel-client download and binary from migration/candidate images.
- Moved tunnel-client copy from the shared stage into the final runtime target. The shared stage is now only the Python/control-plane base; maintenance and candidate images no longer ship the tunnel executable.
- Removed the common-stage `mkdir/chown` layer for project state and `/run/secrets`. The host launcher creates the project directories and Compose bind-mounts them; the offline migration job uses tmpfs paths. Mutable state is no longer duplicated inside the image or needlessly chowned during build.
- Candidate target now explicitly switches to root for pip installation and switches back to UID 65532 for the final candidate image; this protects the dependency-install path after the maintenance stage's non-root default.
- CI asserts positive and negative image contents for both targets and the build-user transition. No runtime source, host or production changes.

## 2026-12-04 — make the build-tool exclusion test token-specific

- CI #231 unit tests failed only because the maintenance-stage test searched for the generic substring `tar` in the tunnel download block; this also matches unrelated identifiers such as `TARGETARCH`. Replaced it with exact checks for tar extraction and the apt package list. Rerun full CI and secret scan.


## 2026-12-04 — validate the refined runtime and maintenance image split

- CI #236 PASS and Secret Scan #552 PASS on code head `8052de3c`. The build completed both runtime and maintenance targets; smoke checks passed; Compose mount/credential isolation passed; unadmitted named build contexts were rejected; whitespace checks passed.
- CI #233 had exposed a missing `/out` directory in the isolated `security-downloads` stage after the common image state layer was removed. The stage now creates `/out` and its Gitleaks extraction directory locally. The fix preserves the intended stage isolation and adds no service or dependency.
- Confirmed the final runtime stage now runs `pip check` after its optional hash-enforced dependency install, matching the candidate stage. The contract test asserts both. The hashless source requirements input still prevents candidate runtime qualification; hash enforcement remains enabled.
- No source runtime was imported or modified. No tunnel, host service, router or production system was changed.

