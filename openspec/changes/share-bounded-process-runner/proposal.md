# Proposal: Share bounded native process execution

## Why

Codebase Memory and OpenSpec currently maintain separate implementations of subprocess supervision. Both need concurrent stdout/stderr draining, deadlines, bounded output and complete process-group cleanup. Keeping two copies increases maintenance cost and allows security behavior to drift.

## What Changes

- Add one internal bounded process runner for fixed argument vectors.
- Keep per-adapter working directories, environment allowlists, timeouts, output budgets and exit-code semantics in the adapters.
- Preserve Codebase Memory's per-stream cap and OpenSpec's aggregate cap.
- Add direct tests for output limits, deadlines and descendant cleanup.

## Capabilities

### Modified Capabilities

- native-developer-ecosystem: standardize the low-level process lifecycle without creating a generic shell interface.

## Impact

- Adds one internal module and focused tests.
- Removes duplicate subprocess supervision from two adapters.
- Adds no dependency, daemon, network endpoint or public MCP tool.
