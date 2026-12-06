# Tasks: Local-only projects

## 1. Storage foundation (implemented)

- [x] 1.1 `mcp_lab.snapshot.create_snapshot`: a recoverable copy of a project
  directory taken before changes, with cache/build/dependency exclusions and
  byte/file-count bounds; a failed snapshot leaves no partial destination.
  Acceptance: snapshot tests (exclusions, bounds, no-Git, fresh destination).
- [x] 1.2 `diff_trees`: file-level added/removed/modified reporting with a
  bounded unified diff for modified text files and no inline content for
  binary/oversized files; excluded paths ignored. Acceptance: diff tests.
- [x] 1.3 `mirror`: apply a work area to the project or roll the project back
  to a snapshot, never deleting excluded target paths. Acceptance: apply and
  rollback tests, including excluded-path preservation.
- [x] 1.4 Ordinary copying is the verified mechanism; the snapshot reports the
  method, with reflink/CoW documented as the optimization where the filesystem
  supports it (the qualified ext4 host has none). Acceptance: method reported.

## 2. Unified project model (specified, not yet built)

- [ ] 2.1 One compact Workspace/Project model: project_id, type (local-only /
  local-git / remote-git / hybrid), local path or remote source, Git presence,
  remote presence, storage backend, allowed operations, save policy, state,
  linked tasks, change history.
- [ ] 2.2 Capability gating: commit unavailable for Local-only, push/PR require
  a remote, register/edit/snapshot/diff/apply/rollback available to all types.
- [ ] 2.3 One execution contract with minimal storage adapters (Git backend
  unchanged; file-snapshot backend for Local-only); no second orchestrator.

## 3. Local-only execution integration (specified, not yet built)

- [ ] 3.1 Non-Git run path: snapshot → work area → worker through the existing
  broker → checks → `diff_trees` result → apply/rollback via `mirror`.
- [ ] 3.2 Source-is-integrity check before apply (the project is unchanged
  after the snapshot); ownership/attempt fencing, CAS completion and recovery
  reused from the Core; the broker never writes ownership.
- [ ] 3.3 Per-type save policies with safe defaults (no data destruction, no
  force push, no auto remote publish, no auto PR for local projects; absence
  of Git is not an error).

## 4. Qualification (not yet done)

- [ ] 4.1 End-to-end scenario A (Local-only): register, analyse, change files,
  test, diff, apply, snapshot, rollback — with Git required at no stage.
- [ ] 4.2 Scenarios B (Local Git), C (Remote Git), D (Hybrid) end to end.
- [ ] 4.3 Concurrency, cancellation, ownership loss, worker crash and recovery
  across the project types.

## 5. Closure

- [ ] 5.1 ROADMAP update and spec sync when the Local-only execution path is
  implemented and qualified; the change stays open until then.