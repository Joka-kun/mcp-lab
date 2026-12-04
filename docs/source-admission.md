# Source admission and consolidation policy

This policy governs how existing implementation is reviewed and admitted into the MCP Lab monorepo. It is intentionally stricter than a normal file copy.

## Admission prerequisites

Every source admission must identify:

- canonical source root and owner-approved scope;
- expected Git HEAD, or an explicit no-Git state;
- exact relative paths, file modes, sizes and SHA-256 values;
- tracked, staged, modified and untracked state;
- nested repositories, submodules, symlinks and ancestor symlinks;
- license and ownership status;
- dependency inventory and existing test commands;
- reviewed secret-scan result;
- ignored/excluded files report;
- immutable source snapshot or commit identity.

If any prerequisite is missing or ambiguous, the source remains HOLD and is not imported.

## Current observed source checkpoint — 2026-12-04

This is a read-only provenance checkpoint, not an admission receipt or permission to copy source.

### Source and deployment authority

- The Home Lab project tree is /olympus/hermes-data/projects/Home_Lab.
- The deployment manifest at /opt/homelab-ai-dev/deployment_sha256.json declares /olympus/hermes-data/projects/Home_Lab/source/runtime as source_of_truth.
- The active selector is /olympus/hermes-data/projects/Home_Lab/source/deployment/deploy_runtime_20261130.sh.
- /opt/homelab-ai-dev/runtime is a generated, parity-checked deployment. The selector explicitly says not to edit it in place.
- The deployed set is composed from source/runtime plus seven explicitly selected modules from source/candidates. The selector excludes homelab_fcc_temporary.py and enforces an explicit basename-collision allowlist. Therefore, neither the whole project tree nor either source directory can be copied wholesale.
- /home/core/homelab-mcp is historical bootstrap material, not the current source-of-truth path. The original source/SOURCE_MANIFEST.json was created on 2026-11-27 and records that older root and a 59-file capture. source/README.md explicitly classifies that manifest and the old runtime inventory as historical rather than current source authority.

### Read-only identity and Git observations

- source/runtime/server.py and /opt/homelab-ai-dev/runtime/server.py were read independently. Both are 20,317 bytes and have SHA-256 bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286.
- The project source Git checkout is on branch main at bc366c6a1501d2a6c10fac16cd4b76325c4778b7.
- The latest read-only Git audit reported tracked modifications to ROADMAP.md and WORK_LOG.md, plus five untracked paths.
- The audit inspected 30 directories and 358 entries. It found no nested Git repositories or symlinks in the scanned scope, but full_marker_audit=false, exhaustive=false, and canonical_root_status=CANDIDATE_ROOT_REVIEW_REQUIRED.
- The matching server.py hash proves identity of that file only. It does not prove complete source-set parity, dependency closure, service state or configuration freshness.

### Admission decision

**HOLD — source root identified, source admission not accepted.**

The path declared by the deployment manifest is now known, but the exhaustive source inventory, exact active deployment closure, dirty/untracked disposition, file modes, licenses, dependency closure and test evidence are not yet qualified. The old 2026-11-27 manifest cannot substitute for a current admission manifest.

No source files were copied, moved, staged, deleted or modified during this checkpoint. No production profile, tunnel, service, port or router was changed. Do not clear the dirty worktree or attempt to make it clean as a shortcut; preserve all existing bytes and obtain an explicit reviewed path set.

## Non-destructive rules

- Never use broad staging such as "git add ." or "git add -A".
- Never reset, clean, force-checkout, force-push or rewrite existing history as part of admission.
- Never automatically commit pre-existing dirty changes.
- Never copy .git metadata into a source snapshot.
- Never follow symlinks during source admission.
- Reject unreviewed nested or ancestor Git repositories and unapproved submodules.
- Use an isolated clone or native Git worktree for candidate changes.
- Preserve the original source tree and its working state until the imported module passes acceptance.
- Stage only explicitly reviewed relative paths and verify the resulting tree digest before commit.

## Exclusions

Do not admit credentials, private keys, environment files, customer/user data, databases, caches, logs, backups, model weights, generated artifacts, build outputs or mutable runtime state.

Default candidate limits are 10,000 files and 2 MiB per file. A larger source requires an explicit reviewed exception and a reason.

## Security and test isolation

- Run a native secret scanner on the exact candidate snapshot.
- Keep network disabled by default during tests.
- Do not mount the host home directory, Docker socket or secret stores into candidate test containers.
- Use a pinned runtime image and record its immutable digest.
- Bind every test receipt to the exact source commit/snapshot and test-recipe digest.
- Include negative controls for path traversal, symlinks, permission escalation and stale-source behavior.
- Do not refresh or replace an accepted index when a candidate refresh fails; retain the prior receipt and mark the candidate stale.

## Integration sequence

1. Read-only inventory and source identity verification.
2. Immutable snapshot creation.
3. Secret, license, dependency and test review.
4. Map the source's public behavior to a documented MCP Lab module contract.
5. Extract the smallest useful vertical slice into an isolated branch.
6. Add tests and compatibility adapters; do not copy unrelated files.
7. Run module, contract, integration and security tests.
8. Review the diff and source provenance.
9. Merge only after acceptance; retain rollback references.
10. Leave the original source unchanged until the new module is proven in its intended environment.

## Production cutover

Repository admission does not authorize deployment. A production cutover requires a separate plan with exact target, backup, runtime identity, health checks, owner approval, rollback trigger and post-cutover verification.
