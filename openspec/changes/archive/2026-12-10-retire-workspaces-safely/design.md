# Design

## Context

Workspace metadata is stored in the MCP Lab state database. Projects reference workspace IDs with a SQLite foreign key; workflow run payloads keep workspace IDs in JSON and retain completed history. The current CLI and MCP surface support listing and registration only. The canonical workspace resolver deliberately requires a registered ID and validates its path.

## Goals / Non-Goals

**Goals:**
- Provide preview and explicitly confirmed unregister through the existing CLI and canonical MCP server.
- Refuse removal if a project references the workspace or a queued/running workflow contains its ID.
- Preserve files, completed workflow records, and event history.
- Make dependency checks and row deletion one serialized database transaction.

**Non-Goals:**
- Delete or move workspace directories or artifacts.
- Cascade removal into project metadata, execution history, broker audit, or component state.
- Add workspace rename, discovery, archival, or automatic retention policies.

## Decisions

- Add an application service in `state.py` that returns a bounded dependency preview and performs unregister using the same metadata row identity. The mutating operation opens `BEGIN IMMEDIATE`, rereads the workspace, checks `projects` and JSON payloads for active runs (`queued`, `running`, `awaiting_candidate`), then deletes the single metadata row. SQLite's existing foreign key remains a final integrity guard.
- Require both the registered workspace ID and an exact `confirm_name` match. The CLI's `workspace remove <id>` without `--confirm-name` is preview-only; supplying `--confirm-name <name>` requests the guarded mutation. The MCP preview is read-only and available in both server modes; the MCP mutation is exposed only in full mode, matching `workspace_register`.
- Treat a missing directory as removable metadata, but report path availability in preview. Never resolve, traverse, or alter workspace contents during removal.
- Keep completed workflow runs and events unchanged. They retain the original workspace ID as historical metadata; new operations fail closed after that ID is unregistered.
- No database migration or runtime dependency is needed. The current schema already supports the required foreign key and JSON queries.

## Risks / Trade-offs

- [A caller may request removal while a workflow starts concurrently] → Active run persistence verifies the registered workspace ID inside its `BEGIN IMMEDIATE` transaction; removal repeats all dependency checks after acquiring the same SQLite write lock, so one operation wins and the other fails closed.
- [A historical run refers to an unregistered ID] → Preserve the run and event records; expose the ID in existing run history as historical metadata and do not resolve it as an active workspace.
- [Confirmation may be mistyped] → Refuse unless the exact current name matches; preview reports the name before mutation.
- [A project reference can be introduced by another writer] → Check it inside the same transaction and retain the foreign-key constraint as defense in depth.

## Migration Plan

1. Add service, CLI and MCP operations with fail-closed dependency checks.
2. Run focused state, CLI, and MCP tests plus the repository unit suite and strict OpenSpec validation.
3. Build and deploy the candidate image; verify read-only preview, guarded refusal paths, workspace list, status and broker health.
4. After the feature is running, preview all ten test registrations and remove only the nine explicitly temporary entries confirmed by ID and exact name with no blockers. Keep the existing capacity-test registration unless its use is reviewed.
5. Roll back by redeploying the prior image. No schema migration or workspace-file changes require rollback.

## Rename

Base revision `116ad79d`. Rename is metadata-only in the existing registry transaction and maintenance barrier. Compare the exact previous label, allow no-op retries at the target, and reserve the casefolded workspace name. Update the linked project's label only when it shared the previous workspace label. Full mode and CLI expose the same operation. The project-management and read-only profiles keep their current scopes.
