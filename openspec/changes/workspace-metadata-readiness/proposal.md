## Why

Registered projects may have read-only source mounts, private existing Beads data or missing OpenSpec metadata. Agents need a bounded diagnostic before native calls without creating duplicate stores or broadening access.

## What Changes

Add one read-only workspace metadata status operation, available across existing connection profiles. It distinguishes missing, incomplete, unsafe, permission-denied, read-only and conflicting metadata.

## Capabilities

### New Capabilities
- `workspace-metadata-readiness`: advisory workspace-scoped metadata access diagnostics.

### Modified Capabilities

## Impact

MCP catalog, tests and documentation only. No metadata migration, mount, permission or production changes.
