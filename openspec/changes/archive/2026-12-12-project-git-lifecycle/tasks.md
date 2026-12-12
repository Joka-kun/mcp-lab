# Tasks: Git project lifecycle management

## 1. Project Manager module

- [x] 1.1 Add `src/mcp_lab/project_git.py` with one bounded Git helper built on
  `run_bounded_process` and the broker's hardening flags.
- [x] 1.2 Resolve every repository through `state.resolve_workspace` and
  re-verify the Git top level.
- [x] 1.3 Implement `inspect_source`, `list_branches`, `list_history`,
  `list_remotes` with credential redaction.
- [x] 1.4 Implement `validate_repository` with connectivity-only integrity and
  a rollback-capability report.
- [x] 1.5 Implement the shared two-repository scratch fetch helper.
- [x] 1.6 Implement `compare_repositories` with merge base, ahead/behind, file
  differences, tree identity and duplicate-clone evidence.

## 2. Merge

- [x] 2.1 Implement `merge_preview`: scratch fetch, merge base, optional
  destination prefix, `merge-tree --write-tree`, conflict list, persisted plan.
- [x] 2.2 Implement `merge_apply`: plan re-verification, HEAD re-observation,
  recompute, tree equality, broker write, receipt.
- [x] 2.3 Enforce create-only branch naming and never overwrite an existing
  branch.
- [x] 2.4 Implement conflict strategies `refuse`, `target`, `source`.

## 3. Broker

- [x] 3.1 Add the `workspace.git.merge` operation reusing the hardened Git
  template and the compare-and-swap `update-ref` transaction.
- [x] 3.2 Register it as state-changing so the audit fails closed.
- [x] 3.3 Verify Git metadata ACLs before writing.

## 4. Surface

- [x] 4.1 Add the eight MCP tools to `create_server` and the tool-set tests.
- [x] 4.2 Add the `mcp-lab project git` CLI group.

## 5. Verification

- [x] 5.1 Tests: shared history, independent history, conflicting files, same
  branch names, uncommitted changes, HEAD moved between preview and apply,
  repeated apply, unavailable source, substituted path, interrupted apply,
  recovery after error.
- [x] 5.2 Assert source worktrees and indexes are unchanged by every operation.
- [x] 5.3 Full regression suite green.

## 6. Closure

- [x] 6.1 Update ROADMAP.md and CHANGELOG.md.
- [x] 6.2 Close the Beads tasks with receipts.
- [x] 6.3 Run strict OpenSpec validation and archive the change.