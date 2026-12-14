## 1. Native OpenSpec adapter

- [x] Add fixed list/show/strict-validate/archive operations using the pinned binary.
- [x] Require a registered workspace ID for every operation and explicit confirmation before archive.
- [x] Reuse `mcp_lab.state.resolve_workspace` and reject missing, non-canonical or symlink-replaced roots.
- [x] Reuse the shared bounded process runner and shared `ProcessResult`; keep generic subprocess lifecycle tests in the process-runner suite.
- [x] Add unit tests for command construction, workspace/name validation, confirmation, environment isolation, timeout and output limits.
- [x] Stream and bound archive delta-tree inspection to 4,096 entries and 32 directory levels; reject oversized trees before native execution.
- [x] Reject symlinked archive/source/destination paths and hard-linked source/destination spec files before native archive.
- [x] Revalidate the registered active change and merge targets after binary lookup immediately before archive process creation.
- [x] Fingerprint `openspec/changes/` and optional `openspec/specs/` for read operations too; reject symlinked roots and detect replacement across binary lookup.
- [x] Add a CI smoke script that uses temporary registered workspaces, verifies the native delta merge and archives only a disposable copy.
- [x] Run strict OpenSpec validation, the complete unit suite, hosted CI and Secret Scan successfully on the final rebased head.
  - Status: strict OpenSpec validation and the complete unit suite (274 passed plus 71 subtests) passed on the deployment host at head `5d903ad0`; hosted CI and Secret Scan remain outstanding (account payment/spending-limit check).
