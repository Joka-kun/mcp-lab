## Why

MCP Lab's previous repository work focused on a migration scaffold and historical runtime compatibility. The product requirement is a greenfield self-hosted AI infrastructure and developer platform. Continuing to optimize the migration path would preserve legacy complexity without establishing the required product.

The Developer Ecosystem is mandatory: Beads, OpenSpec, Codebase Memory and Superpowers must be integrated as native, independently maintainable components.

## What Changes

- Establish one canonical MCP Core with infrastructure and developer capability packs.
- Adopt the four mandatory upstream components without rewriting native functionality.
- Define data ownership, security boundaries, revision freshness, evidence-gated completion and independent component lifecycle.
- Replace legacy migration acceptance gates with greenfield MCP, Developer Ecosystem and infrastructure acceptance tests.
- Preserve previous migration documentation as historical evidence only.

## Capabilities

- `platform-core`
- `developer-ecosystem`
- `infrastructure-capabilities`
- `component-lifecycle`

## Impact

Updates product scope, architecture, version/compatibility manifests, CI qualification and agent workflow. It does not authorize production cutover or modify any live host, tunnel, router or service.
