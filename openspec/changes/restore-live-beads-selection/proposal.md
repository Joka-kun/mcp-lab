## Why

Live metadata recognizes a workspace Beads store while task dispatch looks only in the registry.

## What Changes

Use the registered workspace store under the existing maintenance and workspace gates. Verify the bundled executable against the native pin. Preserve sandbox isolation.

## Capabilities

### New Capabilities

- `live-beads-selection` selects an existing native store.

## Impact

Rust task adapter and executable resolution. No migration or new store.
