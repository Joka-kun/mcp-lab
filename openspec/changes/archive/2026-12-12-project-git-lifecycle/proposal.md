# Proposal: Git project lifecycle management

## Why

MCP Lab can attach, inspect and publish Git projects, but it cannot take two
existing repositories, analyse them, and safely combine them into one project
while preserving Git history. Today the only Git mutation is
`workspace.git.publish`, which writes one verified branch from a single
workspace. There is no bounded way to inspect a second repository, compare two
repositories, preview a merge, or apply one.

Without this capability an operator must leave MCP Lab, run ad-hoc Git commands
by hand, and re-attach the result. That loses the product's guarantees: bounded
processes, registered-workspace validation, compare-and-swap refs, audit and
"never touch the user's worktree or index".

## What Changes

- Add one Project Manager module, `mcp_lab.project_git`, owning every Git
  project-lifecycle operation. It reuses the shared bounded process runner, the
  canonical workspace resolver and the existing broker Git hardening template.
- Add read-only operations: source inspection, branch listing, bounded history,
  remote listing with credential redaction, repository validation, and
  two-repository comparison (merge base, ahead/behind, file differences,
  duplicate-clone and relationship detection).
- Add a two-phase merge: `merge_preview` computes the result in a disposable
  scratch repository and persists a plan; `merge_apply` re-verifies the plan,
  recomputes, and writes the result as a new uniquely named branch through the
  Host Execution Broker.
- Add one broker operation, `workspace.git.merge`, reusing the existing
  hardened Git invocation template, temporary-index transaction and
  compare-and-swap `update-ref`, and audited like every other broker operation.
- Expose the operations through the existing MCP tool catalog and a
  `mcp-lab project git` CLI group. No parallel registry, scheduler or Git
  engine is introduced.

## Capabilities

### New Capabilities

- project-git-lifecycle: discover, inspect, compare, validate, preview and
  apply Git project merges through one bounded Project Manager surface.

### Modified Capabilities

- project-connections: registered projects become the identity used by every
  Git lifecycle operation; duplicate clones and project relationships become
  observable.
- host-execution-broker: the broker gains one audited, confirmed Git merge
  operation alongside `workspace.git.publish`.

## Impact

- Adds one module, one broker operation, eight MCP tools and one CLI group.
- No new runtime dependency, no second project registry, no second scheduler.
- Source repositories are never mutated while a result is being formed; the
  only write is one new branch ref in the target repository.
- Existing projects, branches and worktrees are unaffected; no automatic
  checkout, push, reset, clean, force-push or history rewrite.