# Design: Local-only projects

## Context

The execution path is Git-centric. The mission requires four project types
sharing one execution contract, with Local-only (no Git) as the P0 gap. This
change lands the Local-only storage foundation and specifies the integration;
it does not duplicate the worker/broker execution mechanism.

## Decisions

### D1 — One execution contract, minimal storage adapters

The worker launch, broker authorization, checks and result collection are
shared across project types. Only the storage/versioning layer differs:

- **Git backend** (Local Git, Remote Git, Hybrid): `base_commit`, checkout at
  that commit, Git patches, verified Git tree — the existing path, unchanged.
- **File-snapshot backend** (Local-only): a snapshot of the directory is the
  recoverable base point; the worker runs against a work area; changes are a
  file-level diff; apply mirrors the work area onto the project; rollback
  mirrors the snapshot back.

There is no second orchestrator and no parallel worker launcher: the Local-only
path reuses the same broker and `docker_worker` container hardening, swapping
only the versioning primitives.

### D2 — Snapshot is a recoverable point taken before changes

`create_snapshot(source, destination)` copies the project into a fresh
destination before any change, so a recoverable state point always exists.
Exclusions (caches, build artifacts, virtualenvs, dependency trees) keep
snapshots small without excluding sources. Byte and file-count bounds turn an
oversized copy into a typed refusal rather than an unbounded full copy of a
large project. A failed snapshot leaves no partial destination.

### D3 — Ordinary copy is the verified mechanism; reflink is the optimization

The qualified verification host is ext4, which has no reflink/CoW, so ordinary
copying is the verified path. Where the filesystem supports it (btrfs/xfs/
apfs), a reflink copy is the preferred efficient mechanism; the snapshot API
reports the method used. This matches the mission: prefer reflink when
available, ordinary copy as the verified fallback.

### D4 — File-level diff, bounded

`diff_trees(before, after)` reports added/removed/modified files by relative
path. Modified text files carry a bounded unified diff; binary or oversized
files are reported as modified without inline content. Excluded paths are
ignored, so cache churn never pollutes the diff.

### D5 — Mirror applies and rolls back, preserving exclusions

`mirror(source, target)` makes `target` match `source` for non-excluded paths:
files absent from the source are removed from the target, source files are
copied over. Used both to apply a work area to the project and to roll the
project back to a snapshot. Excluded paths in the target are never deleted (a
snapshot carries no caches/dependencies, so mirroring must not remove them
from the project). This is the safety property that makes rollback non-
destructive to the parts of the project a snapshot never captured.

### D6 — Unified capability-based project model (specified, not yet built)

One compact Workspace/Project model describes: project_id, type (local-only /
local-git / remote-git / hybrid), local path or remote source, Git presence,
remote presence, storage backend, allowed operations (capabilities), save
policy, current state, linked tasks and change history. Capabilities gate
operations: `commit` is unavailable for Local-only, `push`/PR require a remote,
while register/edit/snapshot/diff/apply/rollback are available to all types.
The model is additive; it does not fork the execution path into four systems.

### D7 — Save policies are per type, safe by default

Inspect/preview/apply/export-patch/snapshot/restore/rollback are available
where applicable; commit/push/pull/PR only with the matching remote and
permission. Defaults never destroy source data, never overwrite uncommitted
changes, never force-push, never destructive-reset, never delete outside the
workspace, never publish to a remote without permission, and never auto-create
a PR for a local project. Absence of Git is not an error. For Local-only the
result is an applied file change set, a diff, or an exported patch — not a
required Git commit.

### D8 — Execution integration (specified, not yet built)

A non-Git run path: snapshot the project (D2) → prepare a work area → run the
worker through the existing broker against the work area (same isolation,
limits, audit, cancellation) → run checks → `diff_trees` for the result →
apply via `mirror` per the project's save policy, or roll back via `mirror`
from the snapshot. Ownership/attempt fencing, CAS completion and recovery are
reused from the existing Core; the broker never writes ownership. The worker's
source-is-integrity check (the project is unchanged after the snapshot) is
enforced before apply.

## Out of scope (tracked as remaining tasks)

- Execution integration (D8) and the capability-based project model (D6).
- Per-type save-policy enforcement wiring (D7).
- The four end-to-end project-type qualification scenarios.