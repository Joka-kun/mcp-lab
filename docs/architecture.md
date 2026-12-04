# Architecture

## Decision baseline

MCP Lab is one canonical MCP server, one small operator CLI, and a versioned configuration/deployment surface. The official OpenAI tunnel-client is the edge transport. Local agents connect directly to the same MCP server through standard MCP transports.

The current custom gateway in PR #1 is a prototype, not the target production architecture. See [the independent clean-sheet review](architecture/independent-clean-sheet-review.md) and [ADR 0004](adr/0004-direct-mcp-binding.md).

## Runtime topology

~~~text
ChatGPT connector
       |
OpenAI Tunnel service
       |
official tunnel-client
       | main / stdio
       v
one canonical MCP Lab server
       |
tool modules and application logic
       ^
       |
local MCP agents (stdio or loopback Streamable HTTP)

mcp-lab CLI -> tunnel-client, configuration, diagnostics and rollback
~~~

No separate gateway process, database, Redis, message broker or agent runtime is required for the initial product.

## Responsibilities

| Component | Owns | Must not duplicate |
|---|---|---|
| MCP server | Tool definitions, business logic, input/output schemas and MCP protocol | Tunnel polling, OpenAI authentication or vendor-specific agent adapters |
| OpenAI tunnel-client | Tunnel ID, Runtime API Key, polling, response delivery, channel and transport binding | Tool definitions, business logic or a second gateway |
| Operator CLI | Safe setup, config validation, doctor, status, local-agent connection snippets and rollback orchestration | MCP protocol, tunnel protocol or a second secret manager |
| Local agents | MCP client sessions and their own agent workflows | Server-side tool implementations |
| systemd/deployment | Process lifecycle, service identity, resource limits, health checks and rollback | Application routing logic |

## ChatGPT connection and server replacement

The normal ChatGPT path uses the official tunnel-client stdio binding. The operator supplies the Tunnel ID and Runtime API Key; the key stays local as an env/file reference. No Organization ID, Admin API Key or manually assembled HTTP headers are required for this stdio path.

The tunnel-client binds its main channel to an MCP command or URL. Replacing the MCP server therefore changes the configured local binding while retaining the Tunnel ID, Runtime API Key reference and ChatGPT connector. The tool catalogue may change with the server. An identical public catalogue across incompatible implementations is not a current requirement.

Stdio deployment has an important operational constraint: only one active tunnel-client instance per tunnel ID is supported. Do not overlap instances during restart or replacement. The hosted request deadline is 120 seconds; tool calls must finish within that budget.

## Local-agent connection

MCP is the vendor-neutral interface. Use stdio by default for local agents that launch a child process. Use Streamable HTTP for shared clients where a loopback endpoint is useful. The same MCP server implementation owns both transports; do not create an agent-specific server.

A shared bearer token means clients share the same access boundary. Do not claim per-agent isolation until the identity is authenticated and the authorization decision is bound to that identity. Keep mutating operations out of the generic local-agent surface until explicit capabilities and confirmation are implemented.

## Protocol and libraries

- Use the official MCP Python SDK for server/client protocol handling and supported transports.
- Qualify MCP SDK v2.3.0 in an isolated Python 3.12 environment. The existing runtime remains on v1.30.0 until a separate migration passes its 42-tool compatibility gate.
- Use jsonschema or the SDK's schema validation; do not maintain a partial hand-written JSON Schema engine.
- Use the official tunnel-client CLI and configuration as the source of truth for OpenAI tunnel behavior.
- Keep dependency locks and license review separate for runtime dependencies and developer tools.

## Security and operations

- Runtime API keys remain local env/file references and never enter Git, tool descriptions, agent prompts or logs.
- Do not use an Admin API Key in the long-running tunnel daemon.
- Keep the current-account tunnel profile isolated from the older profile.
- Keep HTTP listeners on loopback unless a separate authenticated network design is explicitly approved.
- Environment allowlisting is not process sandboxing. Any configured stdio backend is trusted executable code unless a real OS sandbox is applied.
- Use systemd for process supervision and explicit resource controls; do not add a custom supervisor without a demonstrated gap.
- Health and readiness are separate. A running process is not proof of a working MCP handshake or correct tool catalogue.
- No production profile, service, port, firewall or router changes during repository-only development.

## Conditional multi-backend facade

A gateway is added only if a concrete requirement proves that one server cannot meet the need. Examples are stable public tool names/schemas across incompatible backend implementations or simultaneous aggregation of multiple MCP servers.

If that requirement appears, implement a thin facade using the official MCP SDK Client and Server APIs. Keep it in-process initially. Add JSON Schema validation, contract tests, failure handling and measured latency. Do not implement raw JSON-RPC or introduce a database/Redis/UI by default.

## Deferred capabilities

Separate agent orchestration, memory, generic tool execution, multi-tenant administration, REST/gRPC federation, A2A, UI and distributed observability are not MVP requirements. Add them only when a real user workflow, measurable acceptance criteria and an owner justify their lifecycle and maintenance cost.
