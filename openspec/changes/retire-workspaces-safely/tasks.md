# Tasks

## 1. State lifecycle service

- [x] 1.1 Add a read-only unregister preview that reports path availability and bounded project/workflow blockers; verify existing, missing and unknown workspace cases in state tests.
- [x] 1.2 Add transactional unregister with exact-name confirmation, repeated dependency checks under `BEGIN IMMEDIATE`, foreign-key integrity, and no filesystem/history mutation; verify success, mismatch, dependency and concurrent-write cases in state tests.

## 2. CLI lifecycle

- [x] 2.1 Add `workspace remove <id>` preview and `--confirm-name` mutation; verify JSON output, exit codes, exact confirmation and no side effects on preview in CLI tests.
- [x] 2.2 Update CLI help and workspace documentation with the metadata-only deletion contract; verify each documented example against CLI help.

## 3. Canonical MCP lifecycle

- [x] 3.1 Expose a typed read-only preview in both MCP modes and a confirmed mutation only in full mode; verify tool sets, schemas, refusal and success through server tests.
- [ ] 3.2 Run focused state/CLI/server tests and the complete unit suite; verify no existing workspace registration, project or run behavior regresses.

## 4. Qualification and guarded cleanup

- [x] 4.1 Run strict OpenSpec validation and build the candidate image; verify validation succeeds and the image reports the expected build identity.
- [x] 4.2 Deploy the candidate with rollback image retained; verify health, workspace list, read-only preview and broker status.
- [x] 4.3 Preview all 10 test registrations; unregister only the nine stale generated entries after reviewing exact IDs, names and blockers, retain capacity-test unless reviewed, then verify workspace counts and confirm source directories and historical runs remain unchanged.
- [x] 4.4 Update ROADMAP.md with implementation, test, deployment and cleanup evidence; verify the working tree is clean after commit.

## 5. Confirmed metadata rename

- [x] 5.1 Add transactional rename and full MCP and CLI entry points. Verify collisions, retry, stable IDs and linked project naming.
- [ ] 5.2 Verify the live rename, full MCP profile and backup evidence.
