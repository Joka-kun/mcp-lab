## 1. Native OpenSpec adapter

- [x] Add fixed list/show/strict-validate/archive operations using the pinned binary.
- [x] Require a registered workspace ID for every operation and explicit confirmation before archive.
- [x] Reuse the shared workspace resolver and reject replaced/symlinked roots.
- [x] Reuse the shared bounded process runner; remove duplicate selector and process-group supervision.
- [x] Add unit tests for command construction, workspace/name validation, confirmation, timeout and output limits.
- [x] Add a CI smoke script that uses temporary registered workspaces and archives only a disposable copy.
- [ ] Run strict OpenSpec validation, hosted CI and Secret Scan successfully on the final rebased head.

- [x] Keep OpenSpec adapter tests focused on command mapping, workspace safety, confirmation and domain-error mapping; process lifecycle tests live in the shared runner suite.

- [x] Return the shared `ProcessResult` directly and delegate generic process validation to the shared runner.
