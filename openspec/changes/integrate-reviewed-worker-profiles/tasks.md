# Tasks

## Implementation

- [x] 1.1 Inventory existing verified worker patches and their review identities. Define exact-content collection and reject unverified or changed patches.
- [x] 1.2 Specify bounded metadata and CPU limits and expose the effective MCP connection access profile.
- [x] 1.3 Make fixed Git operations bounded and errors safe. Ensure validation and enqueue are atomic and fail closed.
- [x] 1.4 Reduce redundant SQL reads and temporary files without weakening transaction or cleanup guarantees.
- [x] 1.5 Protect registry recovery with a stable lock and compensate completed renames.
- [x] 1.6 Specify optional language profiles separately. Preserve one canonical MCP surface and add no arbitrary commands.

## Verification and release

- [x] 2.1 Add hermetic `unittest` coverage for exact patch verification, limits, access reporting, Git failure, atomic enqueue, query and temporary-file behavior, recovery, and MCP contract.
- [x] 2.2 Validate the change with the native OpenSpec workflow.
- [ ] 2.3 Run CI against the exact reviewed tree and retain the tree identity, review evidence, and results. Do not mark checks complete without their recorded success.
- [ ] 2.4 Gate rollout on review and CI qualification. Document the operator approval, preserved state, and recovery procedure before any rollout.
