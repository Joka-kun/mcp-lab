## Why

The Rust experiment uses immutable fixtures and reports no Broker capacity. Operators need a native comparison against live data before replacing Python.

## What Changes

- Add an explicit read-only Rust process for status, workspaces and projects on the existing registry and the fixed Broker health protocol.
- Keep production routing, writes and the default fixture mode unchanged. No Python forwarding.

## Capabilities

### New Capabilities

### Modified Capabilities

- `core-status` gains an opt-in observation mode for native migration.

## Impact

Rust stdio, read-only SQLite access and the existing Unix health client. No schema, production image or public endpoint change.

## Registry CLI extension

After the disposable path restriction, the observer also refuses real
non-/tmp mount layouts. Separate operator directory access from disposable
fixtures. Share the observer's protected registry reads with the operator
CLI for inventory and recent workflow metadata. No extra MCP tools, writer,
Broker operations, deployment changes or Python fallback.
