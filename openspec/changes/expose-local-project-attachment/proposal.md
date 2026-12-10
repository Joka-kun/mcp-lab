# Expose local project attachment over MCP

## Why

The existing CLI can attach local Git projects, but the canonical MCP server exposes only workspace registration. A stale published connector catalog and an inspection-only tunnel can additionally hide existing tools.

## What changes

Expose the existing attachment service for local Git roots in full mode and expose registry listing in both modes. Keep the read-only profile, the explicit operator mount boundary, and typed infrastructure authorization. Document the authorized management connection and schema refresh. No new service, storage engine, arbitrary shell or host mount is introduced.

## Capabilities

### Modified Capabilities

- project-connections: explicit local project attachment and listing via the canonical MCP interface.

## Impact

Additive interface v5, tests and operator documentation. Deployment and client catalog refresh are separate operator actions.

An explicit discovery call lists verified repositories inside one operator-selected read-only catalog. A scoped project-management profile makes attachment available without enabling workflow, infrastructure or generic workspace mutations.
