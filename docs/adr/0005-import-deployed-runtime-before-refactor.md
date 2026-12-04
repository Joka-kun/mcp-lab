# ADR 0005: Import the deployed runtime before refactoring

- Status: Superseded by ADR 0008 (2026-12-04)
- Date: 2026-12-04

## Historical context

This decision belonged to the former migration-first plan. The greenfield product decision explicitly rejects importing the deployed runtime as a prerequisite or product architecture.

## Context

The existing MCP server already exposes the current tool catalogue and contains years of domain-specific behavior. Rewriting it into a new abstraction layer before migration would risk losing tools, schemas, permissions and operational edge cases.

## Decision

1. Import the exact source set selected by the active deployment script.
2. Run the selector's read-only deployment parity check before copying.
3. Preserve module names, flat import layout, registration order and dependency pins.
4. Exclude only the explicitly excluded FCC temporary module.
5. Resolve the scoped-router basename collision exactly as the deployment selector does: runtime version wins.
6. Copy source files; never move or delete the original.
7. Keep project indexes, registries and mutable state outside the repository. Re-register projects after migration.
8. Refactor paths, configuration and module boundaries only after the imported runtime passes MCP and tool-catalogue acceptance.

## Consequences

- The first imported runtime is a faithful baseline, not yet a host-neutral package.
- Portability cleanup is incremental and must preserve the tool surface.
- The original source remains available for rollback until the new deployment is accepted.
