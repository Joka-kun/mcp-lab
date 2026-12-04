## Context

The repository contains a Docker-first operator scaffold and an SDK v2.3.0 compatibility probe, but no canonical MCP server. The old runtime's 38 registrar inventory and 41/42-tool contract are historical evidence, not current product requirements.

Official upstream research confirms that the four mandatory Developer Ecosystem projects already own the core functions MCP Lab needs. The product should integrate them rather than reimplement them.

## Goals / Non-Goals

### Goals

- One small MCP Core and one tool registry.
- Two equal domains: infrastructure and developer workflows.
- Native Beads, OpenSpec, Codebase Memory and Superpowers integration.
- Per-capability security, scoped execution and evidence-gated completion.
- Independent component versions, diagnostics, updates, backup and rollback.

### Non-Goals

- Legacy runtime migration or registrar parity.
- A second task database, spec engine, code graph or agent methodology.
- A generic shell or remote execution gateway.
- Premature microservices, message brokers, Redis or Kubernetes.

## Decisions

1. Use official MCP Python SDK v2.3.0 public APIs; STDIO is primary.
2. Keep Core a modular monolith; capability packs are in-process modules.
3. Use Beads 1.3.4 stable and native Dolt; embedded mode is default, server mode only if concurrent writer tests require it.
4. Use OpenSpec 2.3.0 standalone CLI and strict CI validation.
5. Use Codebase Memory 0.12.1 native indexer/CLI with exact-revision freshness receipts.
6. Use original Superpowers 7.0.2 skills through each agent's native plugin/marketplace mechanism; no background service.
7. Keep host/Docker/SSH read-only by default; mutations require explicit authorization and confirmation.
8. Keep the migration branch and docs as historical evidence; do not import its runtime contract.

## Risks / Trade-offs

- Developer binaries increase the Developer profile image size; keep them out of the minimal Core image.
- Beads embedded mode is single-writer; server mode adds operational cost.
- Codebase Memory freshness requires explicit provenance.
- Agent plugin installation differs by harness.
- Migration-only code remains temporarily until dependencies and CI references are checked.
