# ADR 0002: Stable gateway with replaceable MCP backends

- **Status:** Accepted
- **Date:** 2026-12-04

## Context

The OpenAI tunnel client binds a stable tunnel to a local MCP target. If the tunnel profile directly launches each implementation, replacing the server couples backend changes to tunnel configuration and can change the tool surface presented to ChatGPT.

MCP Lab must allow the implementation behind the connector to change without requiring a new tunnel, a new runtime key, or a new ChatGPT connector configuration. It must also preserve public tool names, schemas and permissions when an upstream server is replaced.

## Decision

MCP Lab owns one stable MCP gateway. The OpenAI tunnel client binds its main channel to that gateway. The gateway routes public tool contracts to replaceable upstream MCP backends.

The routing model has three distinct identities:

1. **Public tool contract:** stable client-facing name, description, input schema, permission, timeout and output budget.
2. **Backend identity:** stable logical ID such as primary.
3. **Upstream tool name:** implementation-specific name exposed by the selected backend.

A backend implementation can be replaced behind the same backend ID. The public route remains unchanged. If an implementation changes its upstream tool name or schema, the route must be explicitly reconciled; the gateway must not silently publish an incompatible schema.

The first supported backend transports are:

- stdio, represented as an argv array and launched without a shell;
- streamable-http, using HTTPS, or HTTP bound to loopback only.

Environment variables are not inherited wholesale. A backend receives only an explicit allowlist of non-secret variables. OpenAI runtime/admin keys and other credential-shaped variables are never forwarded to an upstream process.

The registry is built and validated at startup, then frozen. A configuration change creates a new registry snapshot and passes health/contract checks before it replaces the active snapshot.

## Consequences

- ChatGPT keeps the same tunnel ID and runtime key while upstream MCP implementations change.
- Public tool IDs, schemas and authorization remain owned by MCP Lab rather than upstream servers.
- Upstream server SDKs are adapters; the core contracts do not depend on a specific MCP SDK.
- A backend that cannot satisfy a public contract is rejected rather than silently changing the connector surface.
- The gateway adds a process and routing layer; its latency, failure behavior and restart semantics must be measured.
- Production cutover remains blocked until stdio and HTTP adapter tests, tool-surface parity, auth isolation, concurrency tests and rollback are qualified.

## Explicit non-goals

- Do not store runtime or admin API keys in Git, tool schemas, agent prompts or ChatGPT connector settings.
- Do not expose a generic shell or arbitrary process execution tool to remote agents.
- Do not allow backend configuration changes to bypass policy or audit.
- Do not restart or replace the active production tunnel as part of this architectural decision.
