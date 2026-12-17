# Proposal

## Why

Component installation and inventory currently derive the binaries path from the general state directory, which is also the SQLite registry location. This couples executable installation to registry availability and makes temporary project roots share the caller's current state; separating those paths is needed to restore project-local installation semantics and keep lightweight status usable when registry state is unavailable.

## What Changes

- Store new project-specific developer component installs under the selected project checkout's `.state/components/`, independently of the SQLite registry directory.
- Continue to discover bundled components and existing installations in the legacy registry-side component directory, without moving or deleting existing files.
- Keep ordinary component inventory free of installer-only imports and make component inventory resolve its project-local path from the explicit project root.
- Preserve status behavior when the registry cannot be read: component inventory remains independent, while workflow counts report unavailable/unknown through the existing status contract.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `developer-ecosystem`: define project-local component installation, legacy-path compatibility, and independent inventory behavior.

## Impact

Affected code: `src/mcp_lab/artifacts.py`, status and component tests, README/architecture notes, and the `developer-ecosystem` capability spec. No external dependency or MCP tool signature changes. Existing binaries remain in place and discoverable; no migration or filesystem cleanup is required.
