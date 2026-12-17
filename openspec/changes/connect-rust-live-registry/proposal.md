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
