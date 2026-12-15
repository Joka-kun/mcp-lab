# Proposal

## Why

Moving a workspace currently changes its ID or fails for an attached project. An unavailable directory leaves no way to reconnect an existing clone. OpenSpec currently requires writable project metadata. Workspace-local `.beads` and `openspec` trees also sit inside the checkout, so backups and recovery cannot treat them as private operator data.

## What Changes

Preserve IDs on moves, add previewed catalog recovery, and support private per-workspace OpenSpec data alongside existing external Beads. Keep existing project metadata authoritative until an explicit migration. Add a multi-workspace native Beads export so a single backup covers every registered store, and a previewed, reversible migration that relocates existing workspace-local `.beads` and `openspec` trees into private state while quarantining the originals.

## Capabilities

### New Capabilities
- private-workspace-specs
- workspace-store-migration

### Modified Capabilities
- workspace-lifecycle
- backup-restore

## Impact

Registry, Git lifecycle, MCP and CLI, metadata diagnostics, OpenSpec, backup and store migration. Existing projects are not automatically migrated; relocation requires a preview digest and explicit confirmation, and is reversible only while the private copy and the quarantine remain unchanged. No deployment.
