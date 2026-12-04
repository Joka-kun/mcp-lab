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
- Parent process environment is not inherited wholesale. Only explicit non-secret allowlisted variables may be passed to a stdio backend.
- Tunnel runtime/admin keys are never forwarded to upstream servers.
- Mutating tools require scoped capability, exact target, explicit confirmation, audit and rollback.

## Implementation status

The SDK-independent contracts and registry are implemented under packages/contracts. The protocol server, stdio/HTTP backend clients, reload manager and end-to-end transport parity tests remain on the Roadmap.
