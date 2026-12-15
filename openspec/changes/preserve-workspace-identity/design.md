# Design

## Context

Base 37a7291f2f71b3323bed9824727f9533462efa72411abcc005e6eef60ad61c7b plus backup fix 44a17c29. Verify through isolated unittest, real Git fixtures, pinned OpenSpec 2.3.0 and strict validation.

## Goals / Non-Goals

Preserve the workspace UUID, project association and run history. Present labels and full IDs together. Never silently attach by name or remote. No migration of existing local data or recovery of destroyed registry data without backups.

## Decisions

Retain the workspace row during moves and repairs. Restrict recovery to a selected Git root in the configured catalog. Bind confirmation to source registration, candidate path, filesystem identity and Git HEAD. Recheck under the maintenance barrier. Verify remote bindings and recorded history where available. Require a separate acknowledgement when evidence is missing. Keep live work blocked during changes.

Private OpenSpec roots are selected using workspace UUID under private state. Keep native lifecycle and bounded artifact writes. Snapshot private specifications separately from project Git and include them in backup. Keep existing local stores in place and refuse ambiguous choices.

## Risks / Trade-offs

Losing all evidence requires operator judgment. Old Git worktrees and local metadata require a separate migration. A retired registration cannot be inferred from a folder name. Shipping a new catalog requires client refresh. Preserve older backup compatibility and never silently discard live private stores.
