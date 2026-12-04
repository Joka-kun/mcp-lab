# MCP gateway

The gateway is the stable MCP endpoint for ChatGPT and local agents. It owns the public tool catalogue; upstream MCP servers are replaceable implementation backends.

## Responsibilities

- MCP initialize/session lifecycle and stdio / Streamable HTTP transports.
- Stable public tool discovery and route resolution.
- Full input-schema validation before dispatch.
- Authentication, exact-match default-deny authorization and per-agent principals.
- Backend lifecycle, bounded timeouts, output limits and controlled reload.
- Structured audit events, health/readiness and diagnostics.

## Routing invariant

A public tool contract is independent of the upstream implementation. Each route maps:

- public ToolContract;
- stable backend ID;
- upstream tool name.

Backend replacement must not silently change the public tool name, schema or permission. A candidate backend that fails route reconciliation is not promoted.

## Backend security

- stdio uses an argv array and never invokes a shell.
- Streamable HTTP uses HTTPS, or loopback HTTP only.
- Parent process environment is not inherited wholesale. The stdio client passes PATH plus explicit non-secret allowlisted variables.
- Tunnel runtime/admin keys are never forwarded to upstream servers.
- Mutating tools require scoped capability, exact target, explicit confirmation, audit and rollback.

## Implemented core

- Bounded stdio MCP client: initialize, paginated tools/list, tools/call and supervised child shutdown.
- Public route reconciliation against upstream tool names and exact input-schema equality.
- Exact permission checks before upstream calls.
- Basic JSON input validation and public output-byte budgets.
- Fail-closed handling for timeouts and malformed protocol responses.
- Deterministic fake backend integration tests, including secret environment isolation.

## Remaining work

The MCP protocol-facing gateway server, Streamable HTTP backend client, complete JSON Schema validator, controlled config reload, local-agent server, audit/telemetry and live end-to-end acceptance suite remain on the Roadmap. The current dispatch core is not yet a production MCP server.
