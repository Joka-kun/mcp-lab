# Local agent integration

MCP Lab is designed around the MCP protocol, not around one agent vendor. Any local agent that supports an MCP client transport can use the same gateway and public tool catalogue.

## Supported transport direction

| Transport | Intended use | Security default |
|---|---|---|
| stdio | Desktop agents and local coding agents that launch an MCP child process | No listening port; process inherits only explicitly approved configuration |
| Streamable HTTP | Multiple local clients sharing one gateway process | Loopback bind only; authenticated session required before non-loopback exposure |

The two transports must expose the same tool contracts. They are adapters over one registry, not separate implementations.

## Generic stdio client configuration

The following shows the common shape used by MCP clients. Exact configuration-file location and key names vary by agent:

~~~json
{
  "mcpServers": {
    "mcp-lab": {
      "command": "/usr/local/bin/mcp-lab",
      "args": ["agent", "serve", "--transport", "stdio"]
    }
  }
}
~~~

The `agent serve` entrypoint and generic configuration generator now exist and are covered by unit tests. The generated command is intended for a source checkout or an installed CLI package; this repository does not yet publish a release package.

**Identity limitation:** `agent serve` is pinned to the shared `local-agent` principal and does not accept a principal override. All local agents therefore share the same configured grants. This is safer than allowing a client to select a more privileged principal, but it is not per-agent authentication or isolation. Keep this principal read-only until trusted identity binding is implemented.

## Generic Streamable HTTP configuration

The target local endpoint is:

~~~text
http://127.0.0.1:8765/mcp
~~~

It is disabled by default until the HTTP adapter, session handling, authentication and parity suite are implemented. Do not bind it to 0.0.0.0 as a convenience workaround. The current implementation does not start an HTTP listener.

## Agent identity and capabilities

**Target model:** each agent connection should map to a distinct principal with explicit grants, for example:

- platform:health:read
- backend:catalog:read
- tunnel:diagnostics:read

A grant is exact, not a prefix or wildcard. An agent must not gain access merely because another agent or ChatGPT has that capability.

**Current implementation:** all local-agent processes use the shared `local-agent` principal. The CLI does not accept a principal override, but there is not yet a trusted per-agent authentication or identity-binding mechanism. Do not grant this shared principal sensitive or mutating capabilities.

Initial rollout is read-only. Mutating tools will require a dedicated capability, exact target, confirmation phrase, audit record and rollback behavior. Generic shell execution, arbitrary path access and unrestricted service restarts are excluded.

## Agents without MCP support

The CLI is the fallback automation interface. A future constrained JSON/HTTP adapter may support non-MCP clients, but it will call the same application services and permission policy. It must not create a second tool implementation or a weaker authorization path.
