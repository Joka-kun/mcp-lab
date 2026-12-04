# Greenfield MCP Lab Platform

## Why

MCP Lab must become one coherent self-hosted AI infrastructure and developer platform. The previous migration-first framing made legacy runtime import and historical tool counts appear mandatory. That is not the product requirement.

The platform must instead start from current operational needs, keep the Core small, and integrate mature upstream developer tools without reimplementing them.

## What Changes

- Establish a greenfield modular-monolith architecture with one canonical MCP Core.
- Define Core, Developer, Infrastructure and Full installation profiles.
- Make Beads, OpenSpec, Codebase Memory and Superpowers mandatory first-class Developer profile components.
- Define native upstream ownership and thin adapter contracts.
- Add exact upstream pins and SHA-256 artifact digests for Linux amd64/arm64.
- Define index freshness against a clean committed Git revision.
- Define authorization, host-helper boundaries, component lifecycle and independent acceptance evidence.
- Retire migration-specific architecture as a product obligation.

## Impact

Affected areas: MCP Core, operator CLI, Docker/Compose packaging, Developer profile, component manifest, security model, documentation, OpenSpec and CI qualification.

No production host, tunnel, router or Home Lab deployment is changed by this specification.
