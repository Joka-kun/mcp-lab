# ADR 0003: MCP as the local-agent interface

- **Status:** Accepted
- **Date:** 2026-12-04

## Context

MCP Lab must be usable by different local agent products without making the server depend on one vendor's configuration format, extension system or orchestration runtime.

## Decision

MCP is the canonical interface for local agents.

- Local agents connect directly to the canonical MCP server.
- stdio is the default when an agent can launch a local MCP process.
- Streamable HTTP is available for shared local clients; bind to loopback and authenticate before any broader exposure.
- Agent-specific setup snippets are thin client configuration only. They do not contain business logic or a second tool registry.
- The operator CLI may generate connection snippets and run diagnostics; it does not implement a separate agent runtime.

## Authorization

A shared bearer token is a shared access boundary, not per-agent identity. Per-agent capability sets may be introduced only when the server can authenticate the agent and bind that identity to the session. A caller-supplied principal name is not authentication.

Initial rollout is read-only. Mutating operations require scoped capability, exact target, explicit confirmation, audit and rollback. Generic shell, unrestricted path access and root-equivalent operations are excluded.

## Consequences

- Any MCP-compatible local agent can connect without a vendor-specific server implementation.
- The same MCP server owns the tool definitions across supported transports.
- Multi-agent orchestration, memory and task handoff are separate features and are not required merely to expose MCP tools.
