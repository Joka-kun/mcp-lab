# Proposal: Shared bounded native process supervision

## Why

Codebase Memory already requires bounded subprocess execution, concurrent pipe draining and process-group cleanup. OpenSpec needs the same guarantees. Maintaining separate implementations duplicates security-sensitive lifecycle logic and allows timeout, output-limit and descendant-cleanup behavior to drift.

## What Changes

- Add one internal process runner for trusted, pinned upstream executables.
- Route Codebase Memory's native CLI operations through the shared runner.
- Preserve adapter-owned argv, cwd, environment, timeouts, output budgets and domain errors.
- Test output limits, timeouts, exit-code preservation and descendant cleanup.

## Capabilities

### Modified Capabilities

- bounded-native-adapters: native adapter processes are supervised through one shared, bounded implementation.

## Impact

- Adds one internal Python module and focused tests.
- Adds no third-party dependency, daemon, container, network hop or MCP tool.
- Does not expose a general-purpose shell or change the public MCP tool surface.
