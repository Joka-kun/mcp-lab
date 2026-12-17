## Why

Every CLI and MCP status request opens SQLite twice and scans workflow history twice. Counting workspaces and workflow runs in separate reads can also mix states while the coordinator writes.

## What Changes

- Read workspace, queued and running counts in one SQLite statement.
- Preserve the existing status fields, failure behavior and state schema.

## Capabilities

### New Capabilities

- `core-status`: SQLite accounting in the shared CLI and MCP status response.

## Impact

The MCP Lab state and status modules and their local tests. No schema migration or new runtime dependency.
