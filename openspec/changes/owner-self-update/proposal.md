## Why

Operators need to upgrade MCP Lab from a private MCP connection without losing work when the connection disappears.

## What Changes

Expose version status, immutable preview, confirmed apply, rollback and history. Reuse Git, systemd and the paired Compose updater.

## Capabilities

### New Capabilities
- `self-update` controls operator-initiated upgrades.

## Impact

MCP catalog, opt-in host socket and paired Compose updater. No deployment by installation.
