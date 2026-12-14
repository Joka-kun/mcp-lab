# Proposal

## Why

MCP Lab can currently report limited host facts and read Docker inventory, but it has no consistent way to authorize, execute, audit or recover infrastructure operations across different providers. A universal platform needs one target and operation model that can grow from Docker into Compose, Linux, SSH and network management without becoming an arbitrary shell or a collection of separate admin products.

## What Changes

- Add one MCP Lab-owned infrastructure target registry and typed adapter contract, using the existing Core and SQLite state.
- Add a unified operation catalogue with scoped permissions, risk levels, explicit confirmation for changes, audit records, idempotency, deadlines, cancellation and recovery.
- Complete Docker management as the first vertical slice, then add Compose, Linux and network operations in separately qualified steps.
- Support registered local and remote hosts; remote execution must verify SSH host keys and use a restricted typed executor rather than forwarding arbitrary commands.
- Keep one Core and one primary Compose deployment; do not add a separate admin product, daemon, database or deployment profile.
- Preserve the current offline/local-first workflow. Remote connectivity is explicit and only enabled for registered targets.
- Treat rootful Docker control as host-administrator authority; prefer rootless targets where practical and make privilege limitations visible.

## Capabilities

### New Capabilities

- `infrastructure-control`: Registered infrastructure targets, typed operations, permission/confirmation policy, bounded execution, audit and recovery across provider adapters.

### Modified Capabilities

None. The existing OpenSpec capability set has no durable infrastructure-control specification yet; the in-flight greenfield change contains only an initial diagnostic boundary.

## Impact

Affected areas include MCP tool registration, CLI, SQLite schema/repositories, process supervision, Docker/SSH adapters, Compose packaging, documentation and isolated security/integration tests. The design must account for root-equivalent authority exposed by a rootful Docker Engine, SSH host-key and credential management, streamed logs, destructive resource operations and the absence of the live Beads database or deployment host shell access in this planning environment. No live infrastructure will be changed by this proposal.
