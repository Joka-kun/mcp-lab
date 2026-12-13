## Why

Clients can lose an otherwise valid publication export when the transport cannot carry a large response. Preserve the verified export and add a bounded continuation protocol.

## What Changes

- Opt-in byte pages for the existing verified export.
- Whole-payload SHA-256 and exact reviewed-tree binding.
- No new storage, service, permission or GitHub publication operation.

## Capabilities

### New Capabilities
- bounded-publication-export: bounded transport of an approved export.

### Modified Capabilities

## Impact

MCP export arguments, delivery, tests and client documentation. The full response remains supported.
