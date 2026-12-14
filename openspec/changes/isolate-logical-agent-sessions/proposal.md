# Proposal

## Why

Multiplexed MCP clients share a process principal. Independent task ownership must not trust advisory agent labels.

## What Changes

- Issue server-generated logical session capabilities and scope developer calls to them.
- Retain the legacy channel principal when no capability is supplied.
- Preserve Beads lease authority, attempt fencing and profile authorization.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `developer-control-plane`: independent logical sessions on shared MCP channels.

## Impact

Developer MCP tools, tests, workflow documentation and interface version. No database or service changes.
