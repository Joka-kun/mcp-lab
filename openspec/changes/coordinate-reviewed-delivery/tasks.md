# Tasks

- [x] Specify and implement workspace-scoped `dev_queue` inventory, cursor paging, review/base/tree binding, deduplication, stale/conflict signals, and secret-free output; add hermetic unittest coverage.
- [x] Implement paged approved preview and isolated exact-tree integration with re-verification; test invalidation when the tree changes.
- [x] Add same-process live-claim protection and blocked-task rejection; test concurrent claims and blocked dependencies.
- [x] Add main/production evidence gates, explicit confirmation, and rollback handling; test refusal without required evidence and recovery paths.
- [ ] Run the unittest suite and qualify the change in CI; record exact-tree evidence.
- [ ] Propose rollout separately, including rollback readiness; do not deploy without separate explicit confirmation.
