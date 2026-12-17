# Proposal: Greenfield MCP Lab Platform

## Why

The repository's earlier direction centered on importing a historical Home Lab MCP runtime, its registrar layout and legacy tool catalogue. That migration is not the product requirement. It risks preserving owner-specific assumptions and duplicating systems that already have mature upstream implementations.

MCP Lab needs a coherent self-hosted product for AI-assisted software development and controlled infrastructure operations, with a small first-party integration layer and clear ownership boundaries.

## What Changes

- Establish two product domains: Developer Ecosystem and Infrastructure.
- Make Beads, OpenSpec, Codebase Memory and Superpowers mandatory first-class Developer Ecosystem components.
- Keep their native data models, CLI/MCP interfaces and agent-side skill systems authoritative.
- Use the repository-managed Beads registry for MCP Lab engineering work. Use disposable fixtures for Beads artifact qualification, separate from the live task store.
- Replace the placeholder service/package decomposition with one canonical MCP Core.
- Add explicit component pins, artifact digests, qualification gates and a persistent roadmap.
- Start from the clean main branch; do not migrate legacy runtime internals or require parity with its tool catalogue.

## Capabilities

### New Capabilities

- unified-self-hosted-platform: one MCP Lab product surface for developer and infrastructure workflows.
- native-developer-ecosystem: lifecycle integration for Beads, OpenSpec, Codebase Memory and Superpowers.
- canonical-mcp-core: one official-SDK MCP server with bounded native adapters.

### Modified Capabilities

None.

## Impact

- Runtime: one small Python MCP Core using the official MCP SDK.
- Upstream: four mandatory Developer Ecosystem components plus the official OpenAI tunnel-client.
- Security: explicit workspace boundaries, fixed native executables, artifact verification and privilege separation.
- Operations: independent component lifecycle, rollback and evidence-driven qualification.
- Repository: remove unused service/package placeholders and keep a separate root ROADMAP.
