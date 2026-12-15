## 1. Stable identity
- [x] 1.1 Test moves with attached projects and active work. Preserve IDs and roll back failed moves.
- [x] 1.2 Implement catalog-bound repair preview and guarded application via CLI and MCP. Test stale evidence, unsafe paths and permissions.

## 2. Private data
- [x] 2.1 Route OpenSpec lookup, bootstrap, validation, authoring, history and archive by ID. Test conflicts and isolation.
- [x] 2.2 Verify a private specification backup and restore, including compatibility with older bundles.
- [x] 2.3 Qualify the pinned native lifecycle on a disposable workspace.

## 3. Delivery
- [x] 3.1 Update documentation, run strict validation and unittest discovery.
- [x] 3.2 Qualify multi-workspace native Beads exports: every initialized store is captured through `bd backup sync`, the recorded remote is enforced without rewriting live stores, and restore stages only the selected workspace.
- [x] 3.3 Qualify existing-data migration: preview digest, explicit confirmation, quarantine of originals, private relocation, receipt binding, status, and rollback that verifies both private and quarantined digests.
- [x] 3.4 Review publication separately and obtain rollout confirmation before deploying to the live stack.
