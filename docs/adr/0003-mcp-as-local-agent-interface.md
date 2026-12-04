# ADR 0003: MCP as the local-agent interface

- Status: Accepted
- Date: 2026-12-04

## Decision

MCP is the vendor-neutral interface for local agents. Agents are clients, not separate server implementations.

- Use stdio when an agent can launch a local process. Generated configurations launch the stable MCP Lab CLI wrapper so the server binding can change without rewriting client configuration.
- Use SSH stdio when a client on another LAN host needs to launch the server on the server host.
- Add Streamable HTTP only when a concrete client cannot use stdio/SSH stdio.
- Keep tool definitions and business logic in one canonical MCP server.
- Do not pass the OpenAI Runtime API Key to local agents.

## Security

A local agent runs under its OS user. Shared bearer credentials do not create per-agent identity. Privileged tools retain their server-side scope checks and confirmation requirements.
