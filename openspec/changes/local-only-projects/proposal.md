# Proposal: Local-only projects (universal project system, type A)

## Why

MCP Lab's execution path is Git-centric: `start_run` captures a `base_commit`
via `git rev-parse HEAD`, verification checks out that commit, results are
Git patches, and the verified tree is a Git tree. A plain directory with no
Git repository therefore cannot be registered for execution, even though
workspace registration itself already accepts any existing directory. The
final mission makes Git and GitHub explicitly optional: a Local-only project
(a normal directory) must be registerable, analyzable, taskable, editable,
testable, diffable, applicable and rollback-able with no `git init`, remote,
commit, PR or `.git` at any stage. This is the mission's main functional gap
and a P0 priority.

## What changes

- A Local-only storage foundation (`mcp_lab.snapshot`): a recoverable
  snapshot of a project directory taken before changes, a file-level diff
  between trees (added/removed/modified with bounded text diffs), and a
  mirror operation that applies a work area to the project or rolls the
  project back to a snapshot. Exclusions keep caches, build artifacts and
  dependency trees out of snapshots without excluding sources; byte and
  file-count bounds avoid unbounded full copies. No Git is required.
- The copy strategy uses ordinary copying as the verified mechanism (the
  qualified ext4 verification host has no reflink); a reflink/CoW copy is the
  documented optimization where the filesystem supports it.

This change lands the storage foundation and the design for the rest. The
execution integration (a non-Git run path that snapshots the project, runs the
worker through the existing broker against a work area, and applies/rolls back
via the snapshot primitives), the unified capability-based project model, and
the per-type save policies are specified here and tracked as remaining tasks;
they are not claimed complete.

## Impact

- Affected specs: new `local-only-projects` (ADDED requirements). The Git
  path (`local-run-recovery`, `developer-control-plane`) is unchanged; the
  Local-only path is additive, sharing the same worker/broker execution
  contract rather than duplicating it.
- Affected code: new `mcp_lab.snapshot` + tests; execution integration and the
  project model are follow-on tasks within this open change.
- No new runtime dependency, no production change. The change stays open
  (unarchived) until the Local-only execution path is implemented and
  qualified.