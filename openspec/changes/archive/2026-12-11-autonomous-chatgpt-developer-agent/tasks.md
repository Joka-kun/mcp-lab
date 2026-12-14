## 1. Beads autonomous task lifecycle

- [x] Add bounded native task search with compact result projection.
- [x] Add deterministic idempotent task creation through native Beads.
- [x] Add title/description/status/priority updates with native CAS guards; keep close behind verified completion.
- [x] Add native dependency add/remove with cycle checking and retry-safe results.
- [x] Record run ID, base commit and verified tree in the native Beads completion receipt.
- [x] Add unit tests and native MCP integration coverage.
- [x] Reuse project-local Beads stores and provision private external per-workspace stores through `BEADS_DIR` and pinned `--stealth` when a source checkout has no `.beads` directory.
- [x] Route task reads/writes, completion and native backup/restore through the same workspace-store resolver.
- [x] Add native integration coverage proving first task creation provisions external Dolt state without creating files in the source checkout.
- [x] Serialize concurrent first-time external Beads store provisioning with a per-workspace owner-only `flock`, re-resolve state under lock and cover four simultaneous first writes with a multiprocessing regression test.
- [x] Coordinate first provisioning and native Beads reads/writes with the shared state maintenance barrier; use shared per-workspace locks for native CLI calls and an exclusive lock for first initialization; publish an owner-only readiness receipt for the lock-free provisioning fast path; keep read-only lock acquisition non-mutating.
- [x] Add regression coverage for exclusive-backup rejection, shared maintenance locking around native reads, writes and task completion, legacy readiness-marker migration/recovery and read-only no-state behavior.
- [x] Execute the pinned Beads native smoke on the canonical deployment and confirm task/dependency lifecycle.

## 2. OpenSpec authoring

- [x] Add native change creation and instructions retrieval.
- [x] Add allowlisted artifact read/write with atomic CAS and no-follow path traversal protection.
- [x] Expose bounded OpenSpec list/show/create/read/write/instructions/validate/archive MCP tools.
- [x] Add unit tests for symlink, hardlink, FIFO, NUL, stale hash, control-character, size-limit and path traversal rejection.
- [x] Extend and execute the disposable OpenSpec lifecycle smoke.

## 3. Superpowers for ChatGPT

- [x] Vendor 15 skill documents from the exact pinned commit and preserve the upstream MIT license.
- [x] Extend the component manifest with allowlisted skill paths and upstream Git blob SHAs.
- [x] Add integrity-checked skill list/read service and read-only MCP tools.
- [x] Add tests for pinned commit, invalid IDs, tampered files, symlink/FIFO substitutions and read-only behavior.
- [x] Verify skill discovery/read through the deployed hosted ChatGPT MCP catalog.

## 4. Codebase Memory autonomy

- [x] Expose receipt status and requested coverage diagnostics through MCP.
- [x] Add exact-HEAD guarded indexing for clean registered workspaces.
- [x] Add regression coverage for stale expected HEAD and dirty workspace behavior.
- [x] Execute native index/search/trace smoke on the canonical MCP Lab workspace and verify a fresh receipt.

## 4a. Operator-approved execution profiles

- [x] Add an operator-owned JSON profile allowlist for worker images and fixed test argv.
- [x] Redact operator profile internals from full, read-only and project-management MCP discovery; expose only profile IDs/default markers, never worker image or argv.
- [x] Expose profile discovery and accept only profile IDs in the MCP claim tool.
- [x] Add unit and MCP schema tests proving arbitrary model-supplied commands/images are rejected.
- [x] Bind each worker to its staged candidate root and ephemeral writable state, and assert both in the self-hosted isolation proof.
- [x] Configure and qualify the production worker/test profiles on the canonical deployment.

## 4b. Stable tool catalog and permission ceilings

- [x] Advertise one canonical tool catalog across full, read-only and project-management connections.
- [x] Enforce write, source-read and publication permissions at invocation time.
- [x] Keep arbitrary workspace registration out of MCP; use catalog discovery and selected project attachment.
- [x] Pin the 53-tool catalog and restricted-profile behavior in unit and CI smoke tests.

## 5. Workspace, patch, review and delivery

- [x] Add bounded Git status and safe HEAD/worktree file reads.
- [x] Add content-based unified-diff submission without a Core-local patch path.
- [x] Bind review and publication to the current Beads attempt.
- [x] Add exact verified-tree publication preview and bounded UTF-8 candidate export.
- [x] Add Host Execution Broker local branch publication using a temporary index and create-only/CAS ref update, base-HEAD CAS, exact-tree verification, safe path/file-mode allowlist, dirty/untracked/ignored conflict checks and no worktree/index mutation.
- [x] Expose `dev_publish_local` with explicit confirmation, current-attempt validation and an idempotent local publication receipt; keep GitHub publication optional.
- [x] Add confirmed publication-receipt recording bound to the current attempt, base commit and verified tree.
- [x] Scope broker Git writes and the resolved Git common directory (including linked worktrees) to the configured project catalog; keep the ACL setup limited to `.git/objects`, `.git/refs` and `.git/logs`.
- [x] Keep the Broker's default private staging home under `execution_root` (0700) instead of container-private `/tmp`, with owner/symlink regression coverage for future identical-path sidecar mounts.
- [x] Add regression tests for exact tree/parent, idempotency, stale HEAD, dirty/untracked collisions, rejection of external linked-worktree metadata, acceptance of in-catalog linked worktrees, audit receipt and unchanged worktree/index.
- [x] Remove Core-local patch-path submission and direct Core GitHub publishing from the MCP tool surface.
- [x] Add unit/integration coverage for file safety, content patch submit, review, preview, export and receipt handoff.
- [x] Disable Git external diff/textconv drivers in workspace status and candidate preview.
- [x] Configure and qualify the operator-owned reviewer executable.
- [x] Qualify the connected GitHub Draft PR handoff against a disposable repository and verify exact tree SHA.

## 6. MCP contract and qualification

- [x] Extend full and read-only tool sets with explicit authority boundaries.
- [x] Add canonical MCP server tool-call tests for Beads, workspace files, skills, operator profiles, content patch submit, review, preview, GitHub export, local Git publication and publication receipts.
- [x] Add MCP schema/authority, delivery receipt, and Broker local branch regression coverage for `dev_publish_local`.
- [x] Run the complete unit suite, compileall, package build, strict OpenSpec validation and native smoke suites.
- [x] Reconcile the deployed build identity with the source commit before rollout.
- [x] Complete hosted ChatGPT acceptance: Beads find/create → OpenSpec authoring → skill read → exact-revision Scout → isolated verification → review → preview → confirmed local branch for local-only workspaces or GitHub-connector Draft PR for bound repositories → publication receipt → Beads completion.
- [x] Design and qualify a Compose-only Broker under rootless Docker without broadening Git metadata ACLs or mounting the Docker socket into Core; preserve identical host paths for Worker bind mounts.
- [x] Verify local branch creation against a disposable registered workspace only after the Docker-only Broker boundary is qualified; do not install the host systemd helper without explicit acceptance of that exception.
- [x] Deploy the qualified build to the deployment host and verify the hosted ChatGPT MCP tool catalog.
- Evidence (2026-12-11, tasks 15/23/31/38/47/71/79/80/82/83/84): Beads native smoke on the canonical deployment via runs `7b5e82de…` and `fb715200…`; OpenSpec lifecycle smoke exercised with the arm64 binary (validate + archive `2026-12-11-demo-change`); skill discovery/read verified through the deployed catalog (`developer_skills_list` returns 15 pinned v7.0.2 skills, `developer_skill_read` returns content); CBM index/search smoke passed on the canonical workspace; worker/test profiles active in the container (`python-unit`, `selfhost-proof`); reviewer qualified (`scripts/review/mcp-lab-review`, both reviews approved); full unit suite 739 tests with only the 12 known environmental errors; deployed build identity reconciled at `ce4577f1`/`7865aff9`; Compose-only Broker qualified (ADR 0028, sidecar healthy); local branch creation verified on the disposable workspace `1c87ac90…`; build deployed to the deployment host with the hosted 53-tool catalog. Tasks 72 and 81 remain open pending the live GitHub Draft PR handoff and the final hosted acceptance pass.
- Evidence (2026-12-11, tasks 72/81): the connected GitHub Draft PR handoff was qualified by production run `ed99d3e2ac5343d9bd96ddb679a783ed` — export produced the exact verified tree `e8569103…`, the deterministic branch `mcp-lab/run-ed99d3e2ac53` was pushed at commit `e93cf40d…` with a matching tree, Draft PR #181 was created and the publication receipt recorded via `dev_record_publication`; the full hosted acceptance chain (Beads find/create → claim → patch → isolated Worker verification → independent review → preview → confirmed export → Draft PR → receipt → Beads completion) ran against the deployed v9 stack and the task closed with the run/base/tree receipt.
