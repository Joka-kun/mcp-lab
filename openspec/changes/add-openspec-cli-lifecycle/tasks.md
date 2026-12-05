## 1. Native OpenSpec adapter

- [x] Add fixed list/show/strict-validate/archive operations using the pinned binary.
- [x] Require a registered workspace ID for every operation and explicit confirmation before archive.
- [x] Reuse the shared workspace resolver and reject replaced/symlinked roots.
- [x] Revalidate the workspace root, `openspec/`, changes directory and active change immediately before native launch, comparing directory identity after binary resolution.
- [x] Reuse the shared bounded process runner and return `ProcessResult` directly; remove duplicate selector, process-group supervision and result wrapper.
- [x] Add unit tests for fixed command mapping, registered-workspace/name validation, confirmation, symlink/inode replacement and domain-error mapping; keep generic timeout/output/descendant lifecycle tests in the shared process-runner suite.
- [x] Add a CI smoke script that uses temporary registered workspaces and archives only a disposable copy.
- [ ] Run strict OpenSpec validation, hosted CI and Secret Scan successfully on the final rebased head.
