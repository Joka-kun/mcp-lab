# Shared contracts

This package is the SDK-independent compatibility boundary for the platform.

## Tool contracts

- Immutable ToolContract metadata.
- Strict tool-name and capability identifiers.
- Bounded timeout and output limits.
- Object input-schema shape with additional properties disabled.
- Deterministic ToolRegistry ordering, duplicate rejection and startup freeze.

## Backend contracts

- BackendSpec identifies a stable logical backend and a concrete stdio or Streamable HTTP target.
- stdio commands are argv arrays; shell command strings are rejected.
- HTTP targets require HTTPS or loopback HTTP and cannot embed credentials or query-string secrets.
- Backend environment forwarding is explicit and rejects credential-shaped variable names.
- ToolRoute maps a stable public ToolContract to a backend ID and upstream tool name.
- BackendRegistry validates routes, freezes before dispatch and permits an implementation target to be replaced before a new snapshot is frozen.

Replacing a backend does not change the public tool contract. A new backend must still satisfy the public schema and behavior before promotion.

This layer validates contract metadata and routing configuration, not invocation payloads. The gateway must perform full JSON Schema validation and authorization before dispatch.
