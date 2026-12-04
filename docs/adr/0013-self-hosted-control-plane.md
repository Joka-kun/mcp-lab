# ADR 0013: MCP Lab owns its self-hosted control plane

- **Status:** Accepted
- **Date:** 2026-12-05
- **Supersedes:** Any assumption that an installed Home Lab is a bootstrap prerequisite or operational authority

## Context

MCP Lab is intended to replace the installed Home Lab system, not extend it. A product that depends on the old system's project registry, AI-dev service, APIs, connectors or daemon cannot independently replace that system and would retain a circular runtime dependency.

## Decision

- MCP Lab is a standalone, self-hosted product with its own installer, runtime, project/workspace metadata, configuration/state, profiles, component lifecycle, health, access policy, audit, backup and recovery.
- Git is authoritative for source history. OpenSpec owns change specifications. Beads/Dolt owns engineering tasks after MCP Lab bootstraps its own verified Beads workspace. Codebase Memory owns only its derived index. Superpowers remains agent-side.
- No installed Home Lab component is a product dependency, source of truth, bootstrap service or required control plane.
- MCP Lab must initialize and operate on a clean host with no other home-lab platform installed or reachable.
- Existing host-management systems may be used only as ordinary hosts or as explicit, optional migration sources. Migration must be scoped, reviewable and never required for normal operation.
- MCP Lab should implement only the project/workspace registry, lifecycle and infrastructure capabilities required by this product. It must not recreate unrelated Home Lab features or import the legacy service topology.

## Bootstrap rule

The project must not deadlock because Beads is not initialized yet. Use MCP Lab's own checksum-pinned candidate installer, verify the upstream artifact digest, then initialize the canonical workspace with `bd init --skip-agents`. Until bootstrap succeeds, use the active OpenSpec change, Git branch and CI as temporary bootstrap evidence; do not fabricate Beads IDs or claim Beads is active.

## Consequences

- All setup, diagnostics, updates and recovery flows are implemented and tested inside MCP Lab.
- Clean-host acceptance must explicitly verify that no Home Lab API, registry or service is contacted.
- Any future Home Lab import is an optional adapter, not a dependency.
