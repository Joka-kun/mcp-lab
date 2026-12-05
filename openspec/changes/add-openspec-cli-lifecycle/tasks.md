## 1. Native OpenSpec adapter

- [x] Add fixed list/show/strict-validate/archive operations using the pinned binary.
- [x] Require explicit workspace and explicit confirmation before archive.
- [x] Reuse the shared bounded process runner with fixed argv, environment allowlist, timeout, combined output cap and process-group cleanup.
- [x] Add unit tests for command construction, path/name validation, confirmation, timeout and output limits.
- [x] Revalidate the selected workspace and archive target immediately before native launch; reject symlink replacement after binary lookup.
- [x] Add CI validation and a scratch-copy archive smoke test.
- [ ] Verify hosted CI, native archive merge and archive movement without touching the active repository.
- [ ] Record passing CI evidence and update component qualification.
