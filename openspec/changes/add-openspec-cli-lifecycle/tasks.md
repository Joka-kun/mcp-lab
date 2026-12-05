## 1. Native OpenSpec adapter

- [x] Add fixed list/show/strict-validate/archive operations using the pinned binary.
- [x] Require a registered workspace ID for every operation and explicit confirmation before archive.
- [x] Reuse the shared workspace resolver and reject replaced/symlinked roots.
- [x] Reuse the shared bounded process runner; remove duplicate selector and process-group supervision.
- [x] Add unit tests for command construction, workspace/name validation, confirmation, timeout and output limits.
- [x] Add a CI smoke script that uses temporary registered workspaces and archives only a disposable copy.
- [ ] Run strict OpenSpec validation, hosted CI and Secret Scan successfully on the final rebased head.


- [ ] Reject symlinked archive/source/destination paths and hard-linked destination spec files before native archive.
- [ ] Revalidate the registered active change after binary lookup immediately before archive process creation.
- [ ] Reuse the shared ProcessResult type and keep generic subprocess tests in the shared process-runner suite.
