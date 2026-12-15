# Proposal

## Why

Moving a workspace currently changes its ID or fails for an attached project. An unavailable directory leaves no way to reconnect an existing clone. OpenSpec currently requires writable project metadata.

## What Changes

Preserve IDs on moves, add previewed catalog recovery, and support private per-workspace OpenSpec data alongside existing external Beads. Keep existing project metadata authoritative until an explicit migration.

## Capabilities

### New Capabilities
- private-workspace-specs

### Modified Capabilities
- workspace-lifecycle

## Impact

Registry, Git lifecycle, MCP and CLI, metadata diagnostics, OpenSpec and backup. Existing projects are not automatically migrated. No deployment.
