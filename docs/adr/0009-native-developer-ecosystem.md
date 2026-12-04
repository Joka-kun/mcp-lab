# ADR 0009: Adopt the four native Developer Ecosystem foundations

- **Status:** Accepted
- **Date:** 2026-12-04

## Context

MCP Lab requires persistent task/dependency management, specification-driven change control, codebase intelligence and repeatable AI engineering methodology. Mature upstream projects already provide these capabilities.

Building replacements would create duplicate sources of truth and impose long-term maintenance cost.

## Decision

The official Developer profile includes all four projects as mandatory first-class components:

- **Beads** owns tasks, dependencies, blockers, readiness and task claims.
- **OpenSpec** owns requirements, change proposals, design/tasks artifacts, validation and archival.
- **Codebase Memory** owns repository indexing, code structure, relationships, search, impact and coverage.
- **Superpowers** owns the agent-side engineering skills and methodology.

MCP Lab owns only integration, authorization, component installation/configuration/diagnostics/update/rollback and end-to-end acceptance.

Use native interfaces:

- Beads CLI `bd` is the default for shell-capable agents; `beads-mcp` is reserved for MCP-only clients.
- OpenSpec CLI and native OPSX workflows manage specification artifacts.
- Codebase Memory's native CLI/API is used for indexing and graph queries; its SQLite graph is not reimplemented.
- Superpowers is installed/discovered through supported agent plugin/skill mechanisms; it is not a daemon.

The default Beads storage mode is embedded Dolt. MCP Lab serializes local task mutations; Dolt server mode is an opt-in only when measured multi-writer concurrency requires it.

## Consequences

- No parallel task database, specification engine, code graph or agent methodology is permitted.
- Beads, OpenSpec, Codebase Memory and Superpowers have independent pinned versions and lifecycle operations.
- Developer profile acceptance must exercise real native workflows, not binary-presence checks.
- ROADMAP remains a milestone/status artifact; Beads remains the task-level source of truth.
