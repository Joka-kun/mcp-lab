# Tasks

- [x] Specify and implement workspace-scoped `dev_queue` inventory, cursor paging, review/base/tree binding, deduplication, stale/conflict signals, and secret-free output; add hermetic unittest coverage.
- [x] Implement paged approved preview and isolated exact-tree integration with re-verification; test invalidation when the tree changes.
- [x] Add same-process live-claim protection and blocked-task rejection; test concurrent claims and blocked dependencies.
- [x] Add main/production evidence gates, explicit confirmation, and rollback handling; test refusal without required evidence and recovery paths.
- [x] Run the unittest suite and qualify the change in CI; record exact-tree evidence.
- [x] Propose rollout separately, including rollback readiness; do not deploy without separate explicit confirmation.
- [x] Add fail-closed local unittest qualification at exact clean head/tree and temporary state and preserve GitHub CI and secret-scan evidence.
- [x] Derive GitHub identity from validated origin and keep deployment behind explicit operator confirmation on clean merged-green main, with bounded Compose invocation and rollback evidence.
- [x] Document portable checkout and CI-mode selection and exercise qualification and refusal paths hermetically.
- [ ] Verify and review the combined Worker tree from base 07ce8388. Record release and rollout evidence separately.
