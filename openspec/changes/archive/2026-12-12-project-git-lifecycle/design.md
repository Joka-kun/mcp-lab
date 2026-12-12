# Design: Git project lifecycle management

## Context

MCP Lab already owns a bounded Git surface:

- `mcp_lab._process.run_bounded_process` — fixed argv, no shell, bounded time
  and output, process-group cleanup.
- `mcp_lab.git.run_git` — the thin bounded Git wrapper used by project
  attachment.
- `mcp_lab.state.resolve_workspace` — registered-workspace validation with
  symlink and path-replacement rejection.
- `mcp_lab.workspace_files` — bounded Git reads and path safety.
- `mcp_lab.broker.BrokerService._publish_workspace_branch` — the hardened Git
  invocation template, temporary-index transaction, dirty/overlap guard and
  compare-and-swap `update-ref` used for local publication.
- `mcp_lab.projects` — the project registry and catalog discovery.

The only Git mutation today is `workspace.git.publish`. There is no compare,
no merge, no branch/history/remote listing and no repository validation.

## Goals

- One Project Manager surface for Git project lifecycle operations.
- Full history preservation for both merged repositories.
- Two-phase merge: preview before apply, with re-verification at apply time.
- Never mutate a source worktree, index, HEAD or existing ref.
- Reuse the broker, the process runner and the registry; add no parallel
  system.

## Non-goals

- No remote push, no automatic checkout, no history rewrite.
- No conflict auto-resolution beyond an explicit per-side strategy.
- No new scheduler, registry, Git engine or service.
- No change to the published branch semantics of `workspace.git.publish`.

## Technical approach

### Module boundary

`src/mcp_lab/project_git.py` owns every operation. It is a library, not a
service: the MCP tools, the CLI and the broker all call into it.

Every operation resolves its repository through
`state.resolve_workspace(workspace_id, allow_name=True)` and then re-verifies
that the resolved root is the Git top level, exactly as
`workspace_files._workspace` does. Arbitrary paths are never accepted.

### Read-only operations

All read operations run through one bounded helper built on
`run_bounded_process` with the same hardening flags the broker uses
(`core.hooksPath=/dev/null`, `core.fsmonitor=false`,
`core.attributesFile=/dev/null`, `commit.gpgsign=false`, `safe.directory` for
catalog roots).

- `inspect_source` — HEAD, branch, dirty summary, remotes, commit count, root
  commit, object format, repository size.
- `list_branches` — local and remote branches with upstream and ahead/behind.
- `list_history` — bounded `git log` with an optional path filter.
- `list_remotes` — names and URLs with credentials redacted.
- `validate_repository` — top-level check, HEAD/ref sanity, connectivity-only
  `git fsck`, and a rollback-capability report.
- `compare_repositories` — fetches both repositories into one disposable
  scratch repository, then reports merge base, ahead/behind, file differences,
  identical-tree detection, shared root commit and duplicate-clone evidence.

Comparison and preview share one scratch helper so the two-repository fetch is
implemented once.

### Merge model

Given a target repository `T` (branch `tb`) and a source repository `S`
(branch `sb`), the result is a new branch in `T` containing both histories.

1. Create a disposable scratch repository under MCP Lab private state.
2. `git fetch` the target branch and the source branch into it. Fetch is
   read-only with respect to both sources.
3. Compute `git merge-base`. A missing base means unrelated histories.
4. If a destination subdirectory is requested, build a synthetic commit whose
   tree is the source tree placed under that prefix, parented on the source
   branch tip. This preserves source history and places files correctly.
5. Merge with `git merge-tree --write-tree --name-only`, adding
   `--allow-unrelated-histories` when there is no merge base. This computes the
   result tree and the conflict set without a worktree.
6. On conflict, apply the requested strategy (`target` or `source`) by taking
   that side's blob for each conflicted path, or refuse when the strategy is
   `refuse`.

The merge commit is created with `git commit-tree` using two parents and fixed
author/committer identity and dates derived from the plan, so re-running the
same plan reproduces the same commit.

### Two-phase contract

`merge_preview` persists a plan containing: plan id, target and source
workspace ids, roots, branches, observed HEADs, merge base, destination,
strategy, computed result tree, conflict list and changed-file list, plus
creation and expiry timestamps.

`merge_apply` loads the plan, rejects expiry and reuse, re-resolves both
workspaces, re-observes both HEADs, recomputes the merge, and requires the
recomputed tree to equal the planned tree. Only then does it write.

### Write path

The write is one broker operation, `workspace.git.merge`, so it inherits the
broker's audit trail, peer authorization and Git metadata ACL checks.

Inside the broker:

1. Re-verify both workspaces are registered and under the configured
   `workspace_root`.
2. Recompute the merge in a scratch repository under the broker data directory.
3. Transfer the result objects into the target repository with
   `git fetch --no-tags <scratch> <ref>`.
4. Create the branch with one `update-ref --stdin` transaction:
   `verify HEAD <expected target HEAD>` then `create refs/heads/<branch>
   <commit>`. `create` fails if the branch already exists, so an existing
   branch is never overwritten.
5. Verify the written ref's tree and parents, then return a receipt.

The target's worktree, index and HEAD are never touched. The source repository
is never written at all.

### Branch naming

`mcp-lab/merge-<plan-id-prefix>`, unique per plan. An operator may supply a
name, which is validated against Git's ref-name rules and must not already
exist.

### Security model

- Registered-workspace validation and Git top-level re-verification for every
  operation.
- Fixed argv only; no shell, no arbitrary command strings.
- Bounded timeout and output on every Git invocation.
- Compare-and-swap on the target HEAD and create-only on the result branch.
- Re-verification of both HEADs between preview and apply.
- Credential redaction on every remote URL returned.
- Scratch repositories live under MCP Lab private state or broker data and are
  removed after the operation.
- The broker audits the merge like every other state-changing operation and
  fails closed when the audit cannot be written.

### Recovery

A plan records its status. An interrupted apply leaves the plan in a non-final
state; a later apply of the same plan re-verifies and either completes or
refuses, and the create-only ref transaction makes a partial write impossible.
Scratch directories are temporary and are cleaned by the enclosing context.

## Trade-offs

- Recomputing the merge at apply time costs one extra scratch computation but
  removes any dependence on scratch state surviving between calls, and makes
  the apply self-verifying.
- `merge-tree` avoids a worktree checkout, which keeps preview cheap; the
  synthetic-prefix commit is the only extra plumbing needed for subdirectory
  merges.
- Routing the write through the broker keeps one mutating Git path and one
  audit trail, at the cost of requiring a configured broker, exactly as local
  publication already does.