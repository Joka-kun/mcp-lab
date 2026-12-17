# ADR 0025: Git is the mandatory project foundation; the no-Git direction is retired

- **Status:** Accepted
- **Date:** 2026-12-07

## Context

The OpenSpec change `local-only-projects` (in progress, 4/14) built support for
projects that are plain directories without Git: a file-versioning foundation
(`mcp_lab.snapshot` — recoverable snapshots, file-level diff, apply/rollback
mirror) plus a specified non-Git execution path, a capability-based project
model including a local-only type, and per-type save policies.

The product direction has since been restated: **every project registered in
MCP Lab must be a Git repository.** Git is the single versioning, base-state,
diff and recovery mechanism for all three supported variants — Local Git,
Remote Git and Hybrid. GitHub and remote servers remain optional, but a plain
folder is no longer an acceptable project: the operator is offered to
initialize Git, and initialization is never executed without explicit
permission.

## Decision

1. **Retire the no-Git direction.** The remaining `local-only-projects` tasks
   (non-Git execution path, local-only capability model, per-type save
   policies, no-Git qualification scenarios) are cancelled. The change is
   closed by removal: its delta requirements were never synced into the main
   specs and must not be.

2. **Remove the duplicated file-versioning mechanism.** Dependency and purpose
   analysis: `mcp_lab.snapshot` was imported only by its own test module
   (`tests/test_snapshot.py`); no product code path used it, because the
   execution integration was never built. Its purpose — a second versioning
   store beside Git — is exactly the duplication Git now replaces. The module
   and its tests are removed. Git natively provides the required mechanisms
   for every project type: exact base commit SHA, isolated worktrees, diffs,
   verifiable commits and restoration.

3. **Keep the isolation and recovery machinery.** The Host Execution Broker,
   Docker Workers, attempt fencing, CAS completion, audit and crash recovery
   are Git-based, already qualified under `host-execution-broker`, and remain
   the single execution mechanism. Nothing in the retired direction replaced
   or duplicated them; the local-only design explicitly reused them.

4. **The unified project model enforces Git at registration.**
   `mcp_lab.projects.attach_project` requires the selected directory to be a
   Git repository root (`git rev-parse --show-toplevel`), which accepts both
   ordinary repositories and linked worktrees. A plain folder is refused with
   explicit guidance to initialize Git; initialization is never performed
   automatically. The workspace registry (`register_workspace`) remains a
   directory-scoped lower-level concept for adapters and checkouts; only
   projects are required to be Git repositories.

5. **Useful tasks are transferred, not lost.** The remaining qualification
   work — end-to-end qualification of the three Git variants (Local Git,
   Remote Git, Hybrid) including concurrency, cancellation, ownership loss and
   crash recovery — is transferred to the ROADMAP as tracked remaining work.
   Beads remains the intended task authority, but this checkout carries only
   the Beads seed/config (no live Dolt store), so task statuses are tracked in
   the ROADMAP until the designated writable checkout is available.

## Consequences

- One versioning mechanism (Git), one execution mechanism (broker + workers),
  no dead code or duplicate tests.
- Project registration fails closed on non-Git directories with actionable
  guidance instead of registering a project that cannot execute.
- The retired change leaves no residue in the main specs; the decision is
  recorded here and summarized in ROADMAP.md.
- Git history preserves the removed snapshot foundation (commit `cab44e71`)
  for reference; re-deriving it is possible but not planned.