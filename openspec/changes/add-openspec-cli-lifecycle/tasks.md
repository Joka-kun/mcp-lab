## 1. Native OpenSpec adapter

- [ ] Port fixed list/show/strict-validate/archive operations onto the current Core branch.
- [ ] Delegate all process supervision to the shared bounded process runner; do not retain a second selector/process-group implementation.
- [ ] Require explicit workspace and explicit confirmation before archive.
- [ ] Preserve the fixed argv, environment allowlist, timeout and 1 MB combined output cap.
- [ ] Add/refresh unit tests for command construction, path/name validation, confirmation, timeout and output limits.
- [ ] Add CI integration for list/show/strict-validate and archive of a disposable completed change.
- [ ] Pass fresh exact-head CI and Secret Scan on the shared-runner integration.
- [ ] Verify native archive merges specs and moves the fixture without touching active repository changes.
