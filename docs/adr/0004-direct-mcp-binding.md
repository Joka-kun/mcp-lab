# ADR 0004: Direct MCP server binding as the default architecture

- **Status:** Accepted as the clean-sheet baseline; production migration not authorized
- **Date:** 2026-12-04
- **Supersedes:** ADR 0002

## Context

The product needs one unified MCP solution connected to ChatGPT through the OpenAI tunnel and accessible to local MCP-compatible agents. The user wants server replacement to retain the Tunnel ID, Runtime API Key and ChatGPT connector.

The clean-sheet review verified that the official tunnel-client already binds a stable tunnel to a local MCP command or URL using stdio or Streamable HTTP. The existing runtime already exposes the same tool implementation through stdio and Streamable HTTP.

An identical public tool catalogue across incompatible backend implementations and simultaneous multi-server federation have not been established as user requirements.

## Decision

Use one canonical MCP server as the product runtime.

- The official tunnel-client owns the OpenAI tunnel connection and binds its main channel directly to the MCP server.
- The MCP server owns the tool catalogue, schemas and application logic.
- Local agents connect directly to the same MCP server through standard stdio or loopback Streamable HTTP.
- A small operator CLI validates configuration and wraps official tunnel-client setup, doctor, run and rollback behavior.
- Use the official MCP Python SDK for protocol and transport behavior, and a maintained JSON Schema validator for dynamic schemas.
- Keep the system a modular monolith. Do not introduce a separate gateway, agent runtime, memory service, tool-execution service, database, Redis, broker or UI without a demonstrated requirement.

Server replacement changes the local MCP command or URL in the approved tunnel-client profile. The Tunnel ID, Runtime API Key reference and ChatGPT connector remain unchanged. The tool catalogue may change with the replacement server.

## Conditional exception

A thin SDK-based facade may be added later only if one of these requirements is confirmed:

1. public tool names and schemas must remain identical across incompatible backend implementations; or
2. multiple MCP servers must be aggregated concurrently into one client-facing catalogue.

If justified, use official MCP SDK Client/Server APIs and contract tests. Keep the facade in-process initially. Do not revive a hand-written JSON-RPC stack or add database/Redis/UI by default.

## Security and operations

- Only Tunnel ID and Runtime API Key are required for normal tunnel operation.
- The Runtime API Key remains a local env/file reference; no Organization ID, Admin API Key or manually assembled HTTP headers are required for the stdio tunnel path.
- Keep the current-account tunnel profile isolated from the older profile.
- Stdio supports one active tunnel-client instance per Tunnel ID; never overlap instances during restart or replacement.
- Hosted requests have a 120-second absolute deadline; tool timeouts must leave room for queue and transport overhead.
- No production profile, server, service, port or router change is authorized by this ADR.

## Consequences

- Less custom protocol and transport code.
- The official tunnel-client and MCP SDK own standard protocol behavior.
- Local agents use a standard MCP client rather than a vendor-specific server.
- Replacing the server may change the visible tool catalogue. If that becomes unacceptable, revisit the conditional facade with a concrete acceptance test.
- Source migration still requires exact source admission, license/dependency review, 42-tool parity and a tested rollback.
