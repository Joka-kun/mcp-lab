# ADR 0002: Stable gateway with replaceable MCP backends

- **Status:** Superseded by [ADR 0004](0004-direct-mcp-binding.md)
- **Original date:** 2026-12-04

> Historical decision only. This ADR captured a gateway-first design before the clean-sheet review verified the capabilities of the existing runtime and the official tunnel-client. It is retained for decision history, not as the current target architecture.

## Context

The OpenAI tunnel client binds a stable tunnel to a local MCP target. If the tunnel profile directly launches each implementation, replacing the server couples backend changes to tunnel configuration and can change the tool surface presented to ChatGPT.

MCP Lab must allow the implementation behind the connector to change without requiring a new tunnel, a new runtime key, or a new ChatGPT connector configuration. It must also preserve public tool names, schemas and permissions when an upstream server is replaced.

## Original decision

MCP Lab owns one stable MCP gateway. The OpenAI tunnel client binds its main channel to that gateway. The gateway routes public tool contracts to replaceable upstream MCP backends.

The routing model has three distinct identities:

1. **Public tool contract:** stable client-facing name, description, input schema, permission, timeout and output budget.
2. **Backend identity:** stable logical ID such as primary.
3. **Upstream tool name:** implementation-specific name exposed by that backend.

A backend implementation can be replaced behind the same backend ID. The public route remains unchanged. If an implementation changes its upstream tool name or schema, the route must be explicitly reconciled; the gateway must not silently publish an incompatible schema.

The first supported backend transports were intended to be stdio and Streamable HTTP.

## Why it was superseded

The clean-sheet review found that:

- the official tunnel-client already binds a stable tunnel directly to an MCP command or URL over stdio or Streamable HTTP;
- the existing deployed MCP runtime already exposes its tool implementation over stdio and Streamable HTTP;
- the user has not confirmed a requirement for an identical public tool catalogue across incompatible servers or concurrent multi-server aggregation;
- the custom gateway adds protocol, routing, identity, lifecycle and configuration code that is not required for direct server replacement.

The gateway prototype remains in PR #1 for reference. It is not production-qualified.

## Consequences of the original decision

The gateway-first design would preserve public tool IDs and schemas across backend changes, but would add a process and routing layer whose latency, failure behavior and restart semantics would need to be measured. That cost is not accepted as part of the minimum architecture.

See ADR 0004 for the current decision.
