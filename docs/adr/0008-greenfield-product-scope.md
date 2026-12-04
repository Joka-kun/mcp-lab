# ADR 0008: MCP Lab is a greenfield product

- **Status:** Accepted
- **Date:** 2026-12-04
- **Supersedes:** legacy-migration assumptions in the previous architecture plan

## Context

The product requirement defines MCP Lab as a unified self-hosted AI infrastructure and developer platform. The previous branch was organized around importing and preserving a historical Home Lab MCP runtime, its registrar layout and its 41/42-tool surface.

That migration-first approach is not a product requirement. It risks preserving implementation details that may be obsolete, personal or more complex than the new product needs.

## Decision

- Design MCP Lab from first principles around current product requirements.
- Treat the old runtime, registrars, tool catalogue, snapshots and migration scripts as reference material only.
- Reuse an old component only after identifying a current requirement, verifying its dependencies and demonstrating that it is simpler/better than a ready-made alternative.
- Do not copy owner-specific addresses, credentials, hostnames, paths or production assumptions.
- Do not make legacy 41/42-tool parity an acceptance gate for the greenfield product.
- Preserve useful Docker, configuration, secret-handling and CI work only where it satisfies the new security and lifecycle contracts.

## Consequences

- The current migration-oriented scaffold must be reassessed and simplified; it is not the target architecture.
- Historical migration evidence may remain in the repository as history, but must not be presented as current product status.
- Product acceptance is defined by the greenfield OpenSpec requirements and ROADMAP, not historical runtime parity.
