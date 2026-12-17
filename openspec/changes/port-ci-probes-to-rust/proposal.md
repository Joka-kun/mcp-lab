## Why

Runtime qualification still depends on Python for two independent black-box suites.

## What Changes

Move the profile matrix and native Beads lifecycle and interruption checks to Rust integration tests.

## Capabilities

### Modified Capabilities

- `platform` retains independent qualification without a Python runtime in the shared CI checks.

## Impact

Shared CI runner, Rust test harness and documentation. No production changes.
