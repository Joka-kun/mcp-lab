# Local agent integration

## Principle

A local agent is an MCP client. MCP Lab should expose one canonical MCP server; it should not implement a separate server or orchestration runtime for each agent vendor.

## Supported transports

| Transport | Use | Security boundary |
|---|---|---|
| stdio | Preferred for a local agent that can launch an MCP server process | No listening port; process runs with its configured OS identity |
| Streamable HTTP | Shared endpoint for multiple local clients | Loopback by default; bearer authentication required by the current shared endpoint |

Both transports must expose the same server implementation and tool definitions. The tunnel-client is not required for local agents.

## Connection model

- On the mini-PC, a local agent can use the server's stdio binding or the loopback HTTP endpoint.
- A desktop agent can use a controlled SSH port-forward to the loopback HTTP endpoint where that deployment is already configured.
- An agent-specific JSON snippet is connection configuration only; it must not contain business logic or a second tool registry.
- The exact executable path and client config are generated only after the canonical server has been admitted and packaged.

## Identity and authorization

The current shared HTTP bearer token is a shared access boundary, not per-agent identity. Do not describe it as per-agent isolation.

If per-agent permissions become necessary, bind each authenticated identity to an explicit capability set. Never trust a principal name supplied by an unauthenticated client. Keep sensitive and mutating tools outside a shared generic agent profile until that boundary is implemented and tested.

## Current prototype limitation

The current PR #1 agent CLI starts the custom gateway over stdio and pins all local agents to one shared local-agent principal. It is not the target production path and does not provide per-agent authentication. Streamable HTTP is not implemented by that CLI.

## Acceptance

- Test with at least two independent MCP clients.
- Verify initialize, discovery, tool call, error handling and disconnect.
- Verify identical tool names and schemas over supported transports.
- Verify authentication failure is denied before tool execution.
- Verify no agent can obtain another agent's privileges by changing a config field.
