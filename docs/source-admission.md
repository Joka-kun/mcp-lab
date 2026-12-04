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

## Non-destructive rules

- Never use broad staging such as git add . or git add -A.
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
