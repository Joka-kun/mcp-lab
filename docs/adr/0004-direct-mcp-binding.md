# ADR 0004: Direct MCP binding for the first-party Core

- **Status:** Partially superseded by [ADR 0008](0008-greenfield-platform-architecture.md).
- **Date:** 2026-12-04.
- **Historical scope:** The first-party MCP Lab endpoint.

## Context

The earlier design assumed that every MCP capability would be served by one canonical MCP server. The Greenfield product now includes upstream components with different native integration types: CLI, agent skills and independent MCP servers.

The official OpenAI tunnel-client already supports local stdio commands and MCP URLs. Reimplementing tunnel authentication, polling, JSON-RPC transport or response delivery would duplicate an established component.

## Decision

- MCP Lab's own first-party tools are exposed by a small MCP Lab Core.
- The official tunnel-client owns OpenAI tunnel authentication, polling, response delivery and ChatGPT connector transport.
- The control CLI owns setup, config validation, diagnostics, component lifecycle and local-agent configuration.
- Local agents may connect directly to native upstream MCP servers over stdio; remote agents may use SSH stdio.
- Upstream MCP servers remain independently runnable and updateable.
- Use tunnel-client multi-channel bindings only after qualifying the exact release and verifying the actual ChatGPT connector channel-routing behavior.
- If a single ChatGPT endpoint is required and direct channel routing is unavailable, use a narrow explicit composition adapter only for the selected upstream tools. Do not build a generic MCP gateway.
- Streamable HTTP remains optional until a real consumer requires it.

## Replacement contract

Replacing the first-party MCP Lab Core must not change the Tunnel ID or Runtime API Key reference.

Upstream capability versions and configurations are managed independently. A change to one upstream must not silently change the first-party Core's schemas or other upstreams.

Every endpoint must pass MCP initialize, tools/list, schema and real tool-call tests before it is declared ready.

## Consequences

- No custom tunnel implementation.
- No universal tool registry duplicating upstream tool contracts.
- The first-party Core owns only its own tools and narrow product adapters.
- Local agents do not need OpenAI tunnel credentials.
- No assumption that every capability belongs in one process.
- The legacy 41/42-tool catalogue is not a compatibility requirement for the Greenfield product.
