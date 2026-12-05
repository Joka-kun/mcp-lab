## 1. Native OpenSpec adapter

- [x] Add fixed list/show/strict-validate/archive operations using the pinned binary.
- [x] Require explicit workspace and explicit confirmation before archive.
- [x] Add fixed argv, environment allowlist, timeout, combined output cap and process-group termination.
- [x] Add unit tests for command construction, path/name validation, confirmation, timeout and output limits.
- [x] Add CI integration for list/show/validate and archive of a disposable completed change.
- [x] Verify native archive merges specs and moves the change without touching the active repository.
- [x] Record passing CI #678 evidence and update the component qualification/roadmap.
