# ADR 0008: MCP Lab is a greenfield product

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

The previous repository direction was organized around importing a historical Home Lab MCP runtime, its registrar layout and its legacy tool catalogue. That migration is not a product requirement and risks preserving obsolete or owner-specific implementation details.

## Decision

- Design MCP Lab from first principles around current product requirements.
- Treat the old runtime, registrars, tool catalogue, snapshots and migration scripts as reference/history only.
- Reuse an old component only after identifying a current requirement and demonstrating that reuse is simpler and safer than an upstream alternative.
- Do not copy owner-specific addresses, credentials, hostnames, paths or production assumptions.
- Do not make legacy 41/42-tool parity an acceptance gate.
- Preserve useful security/CI practices only when they satisfy the new product contract.

## Consequences

The clean product branch starts from main, not from the migration branch. Historical code remains in Git history; migration scaffolding is not part of the new product runtime.
