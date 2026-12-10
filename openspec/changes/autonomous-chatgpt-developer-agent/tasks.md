## 1. Beads autonomous task lifecycle

- [ ] Add bounded task search with a compact result projection.
- [ ] Add deterministic idempotent task creation through native Beads.
- [ ] Add status/priority updates with native CAS guards; keep close behind verified completion.
- [ ] Add native dependency add/remove with cycle checking and retry-safe results.
- [ ] Add unit tests and extend the pinned Beads native smoke.

## 2. OpenSpec authoring

- [ ] Add native change creation and instructions retrieval.
- [ ] Add allowlisted artifact read/write with atomic CAS and no-follow path traversal protection.
- [ ] Expose bounded OpenSpec list/show/create/read/write/instructions/validate/archive MCP tools.
- [ ] Add unit tests for symlink, hardlink, stale hash, size and path traversal rejection.
- [ ] Extend the disposable OpenSpec lifecycle smoke.

## 3. Superpowers for ChatGPT

- [ ] Vendor the required skill documents from the exact pinned commit and preserve the upstream license.
- [ ] Extend the component manifest with allowlisted skill paths and Git blob SHAs.
- [ ] Add integrity-checked skill list/read service and read-only MCP tools.
- [ ] Add tests for pinned commit, invalid IDs, tampered files and read-only behavior.

## 4. Codebase Memory autonomy

- [ ] Expose receipt status and requested coverage diagnostics through MCP.
- [ ] Add exact-HEAD guarded indexing for clean registered workspaces.
- [ ] Add tests for dirty trees, stale expected HEAD, missing binary, stale receipt and successful indexing.

## 5. MCP contract and qualification

- [ ] Extend full and read-only tool sets with explicit authority boundaries.
- [ ] Verify tools/list and tool calls through the canonical MCP server.
- [ ] Run the complete unit suite, compileall, OpenSpec strict validation and native smoke suites.
- [ ] Reconcile the deployed build identity with the source commit before rollout.
- [ ] Complete the ChatGPT hosted acceptance flow: Beads find/create → OpenSpec authoring → skill read → exact-revision Scout → isolated verification → review → preview → confirmed draft PR → Beads completion.
