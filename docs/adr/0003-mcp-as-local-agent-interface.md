# ADR 0003: MCP as the local agent interface

- **Status:** Accepted
- **Date:** 2026-12-04

## Context

MCP Lab must be manageable by different local agent products without making the platform depend on one vendor's configuration format, extension system or orchestration runtime.

## Decision

MCP is the canonical tool interface for local agents.

- stdio is the default local transport because it requires no listening network port and is broadly supported by MCP clients.
- Streamable HTTP is supported for clients that need a shared local endpoint. It binds to loopback by default; non-loopback exposure requires a separate authenticated deployment profile and explicit operator approval.
- The same public tool contracts, permission checks, schemas, timeouts and audit behavior apply to every transport.
- Agent-specific setup snippets are thin configuration examples. They must not contain business logic or a separate copy of the tool registry.
- A small mcp-lab CLI remains available for setup, diagnostics and automation where a local agent does not implement MCP.

## Authorization

Each local agent receives an explicit principal and capability set. Default policy is deny. Agents do not inherit host-wide privileges, tunnel credentials or another agent's grants.

Read-only inventory and health tools are the first management surface. Mutating operations require scoped capabilities, an explicit confirmation token and an auditable result. Generic shell, unrestricted file access, arbitrary Docker control and root-equivalent operations are not part of the generic agent surface.

## Consequences

- Any MCP-compatible local agent can connect through standard transports without a vendor-specific server implementation.
- Agent-specific UI differences remain in documentation, not in the gateway.
- Non-MCP agents can use the CLI or a future constrained JSON/HTTP adapter; no compatibility claim is made for clients that cannot speak MCP.
- The stdio and HTTP adapters must pass the same contract suite before either is considered supported.
