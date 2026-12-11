# Proposal: Bounded OpenSpec lifecycle adapter

## Why

OpenSpec 2.3.0 is pinned and strict validation is exercised in CI, but MCP Lab does not yet expose a bounded operator interface for the native list/show/validate/archive lifecycle. A wrapper must preserve OpenSpec as the only specification engine and prevent accidental archive mutations.

The adapter must also follow MCP Lab's workspace ownership contract: file and process operations use registered workspace IDs, not arbitrary paths.

## What Changes

- Add a narrow `mcp-lab openspec` command group for list, show, strict validation and archive.
- Invoke only the pinned project-local OpenSpec binary using fixed argv, registered workspace ID, explicit cwd and an environment allowlist.
- Reuse the canonical workspace resolver and shared bounded process runner.
- Require explicit workspace registration and a separate `--confirm` for archive.
- Bound child-process time, output and process-group cleanup.
- Add unit tests and a scratch-copy integration test that archives a disposable completed change.

## Capabilities

### New Capabilities

- bounded-openspec-lifecycle: inspect, validate and explicitly archive changes using the native pinned OpenSpec CLI.

### Modified Capabilities

- native-developer-ecosystem: define the safe MCP Lab operator boundary for OpenSpec lifecycle actions and registered workspace selection.

## Impact

- Adds one native adapter module and a small CLI command group.
- Centralizes workspace revalidation for Codebase Memory and OpenSpec.
- Reuses the existing internal process runner; no duplicate subprocess implementation or new runtime dependency.
- Does not change the OpenSpec binary or its data format.
- The repository's active OpenSpec change remains untouched by archive smoke tests.
