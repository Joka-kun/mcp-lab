# Proposal

## Why

MCP Lab can register and list workspaces but has no supported way to retire stale registrations. Test entries whose directories are already gone remain visible, while direct database edits would bypass dependency checks and transactional guarantees.

## What Changes

- Add a guarded workspace unregister operation for CLI and the canonical MCP server.
- Require the caller to identify the registered workspace and confirm its exact current name.
- Refuse removal when a project references the workspace or an active workflow depends on it.
- Remove registry metadata only; never delete or modify workspace files or historical run records.
- Return a bounded preview and a specific refusal reason without partial changes.

## Capabilities

### New Capabilities
- workspace-lifecycle: safely inspect and unregister explicitly registered workspace metadata.

### Modified Capabilities
- None.

## Impact

- Affects the state module, CLI and canonical MCP tool surface, SQLite dependency checks, and workspace state/CLI/server tests.
- Adds no runtime dependency and does not change workspace registration or project-file ownership.
