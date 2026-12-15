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

## Local verification on 2026-12-15

Implementation commit `9bcd73b600a18cc7ddd7dc20d9dee5a954203a0ae0ae08c308701c84a4ae7489`
and tree `14d5b6e02e35e7f828723476313cf1105d26bba58dddc822a1212e503362cda8` in an isolated source clone.

- Local unittest discovery ran 1208 tests with 2 skips and no failures. Strict OpenSpec validation covered 11 changes, 15 specifications and 28 archived changes.
- Pinned OpenSpec 2.3.0 and Beads 1.3.4 passed `scripts/ci/smoke_private_metadata.py` with a read-only source tree, native archive, repair and registry restore. The source root contained only Git metadata.
- The optional native `tests.test_integration_beads` passed separately. A two-project in-process MCP check reused a change name and task key, relocated one project, rejected its name, short ID and project ID as repair selectors, then verified separate tasks and proposal contents by full workspace ID.
- Recovery and backup check the private specification files against committed history. The repair digest covers that revision. Tests include a removed file, a missing branch and a changed revision between preview and confirmation.
- This was local qualification outside the managed developer workflow. No managed run, publication, migration or deployment was performed. Keep this change open for the remaining delivery checks.
