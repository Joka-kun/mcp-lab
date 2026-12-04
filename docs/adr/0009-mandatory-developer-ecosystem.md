# ADR 0009: Mandatory Developer Ecosystem ownership

- Status: Accepted
- Date: 2026-12-04

## Context

MCP Lab must provide an integrated developer platform without recreating mature upstream functionality. Four upstream projects are mandatory first-class components.

## Decision

- Beads owns tasks, dependencies, blockers, readiness, claims and task lifecycle.
- OpenSpec owns requirements, change proposals, specifications, plans, validation and archival.
- Codebase Memory owns repository indexing, parsing, symbol graphs, dependencies and change impact.
- Superpowers owns agent-side engineering methodology and skills.
- Git owns source history; GitHub/CI own collaboration and independent verification.
- MCP Lab owns installation, configuration, authorization, diagnostics, version compatibility, integration and acceptance evidence.

The Developer profile must install and support all four components. Each has an exact version and Linux amd64/arm64 artifact pin or source commit pin in versions/developer-ecosystem.lock.json.

Use Beads 1.3.4 stable, OpenSpec 2.3.0, Codebase Memory 0.12.1 and Superpowers 7.0.2. Beads 1.4.0 release candidates are excluded until a stable release and reversible upgrade qualification exist.

Superpowers is an agent plugin, not a daemon. Codebase Memory uses its own native coordination/index lifecycle; MCP Lab must not add a duplicate indexing service. OpenSpec lifecycle actions are not CI enforcement; independent acceptance checks remain mandatory.

## Consequences

- No parallel task database, specification engine, source indexer or agent methodology may be introduced.
- Native upstream CLI/MCP contracts are preferred over copied implementations.
- Each component must have independent install, health, update, backup/recovery and rollback procedures.
- A presence/version check alone never qualifies an integration.
