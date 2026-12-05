# Proposal: Bounded OpenSpec lifecycle adapter

## Why

OpenSpec 2.3.0 is pinned and its strict validation is exercised in CI, but MCP Lab does not yet expose a bounded operator interface for the native list/show/validate/archive lifecycle. A wrapper must preserve OpenSpec as the only specification engine and prevent accidental archive mutations.

## What Changes

- Add a narrow `mcp-lab openspec` command group for list, show, strict validation and archive.
- Invoke only the pinned project-local OpenSpec binary using fixed argv, registered workspace ID cwd and an environment allowlist.
- Require registered workspace ID selection and a separate `--confirm` for archive.
- Bound child-process time, output and cancellation.
- Add unit tests and a scratch-copy integration test that archives a disposable completed change.

## Capabilities

### New Capabilities

- bounded-openspec-lifecycle: inspect, validate and explicitly archive changes using the native pinned OpenSpec CLI.

### Modified Capabilities

- native-developer-ecosystem: define the safe MCP Lab operator boundary for OpenSpec lifecycle actions.

## Impact

- Adds one native adapter module and a small CLI command group.
- Adds no new runtime dependency and does not change the OpenSpec binary or its data format.
- The repository's active OpenSpec change remains untouched by archive smoke tests.
