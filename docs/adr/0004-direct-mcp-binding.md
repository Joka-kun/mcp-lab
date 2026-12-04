# ADR 0004: Direct MCP server binding as the default

- Status: Accepted
- Date: 2026-12-04
- Supersedes: ADR 0002

## Context

The product needs one canonical MCP server reachable from ChatGPT through Secure MCP Tunnel and from local MCP-compatible agents. The official tunnel-client already supports binding a local stdio command or MCP URL to a tunnel. Reimplementing MCP transport, JSON-RPC, tunnel polling or response delivery adds a second protocol stack without a demonstrated requirement.

## Decision

- One canonical MCP server owns tools, schemas and application logic.
- The official tunnel-client owns tunnel authentication, polling, response delivery and ChatGPT connector transport.
- A small local CLI owns setup, config validation, doctor, server selection, local-agent snippets and service lifecycle.
- Local agents connect directly to the same server over stdio; remote LAN clients can use SSH stdio.
- Streamable HTTP is optional and deferred until a real local client requires it.
- Use the existing production MCP SDK version until the actual 41/42-tool runtime passes a separate upgrade gate.

## Replacement contract

Local configuration stores a Tunnel ID, Runtime API Key reference and server argv. Replacing the server changes only the argv. Tunnel ID, Runtime API Key reference and ChatGPT connector remain unchanged.

A replacement server may expose a different tool catalogue. The CLI must pass MCP initialize, tools/list and input-schema checks before changing the binding. No tools are invoked automatically; business-specific read-only smoke tests require an explicit acceptance plan.

## Consequences

- No custom gateway or duplicate tool registry in the default architecture.
- Local agents do not need OpenAI tunnel credentials.
- Stdio avoids listening ports and keeps the initial deployment small.
- The old gateway prototype remains research history and is not a production dependency.
