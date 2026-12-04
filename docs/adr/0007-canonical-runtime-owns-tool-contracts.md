# ADR 0007: The canonical runtime owns tool contracts and registration

- Status: Superseded by ADR 0010 (2026-12-04)
- Date: 2026-12-04
- Supersedes: the unused parallel registry/auth prototype from the gateway-first branch

## Supersession note

The no-duplicate-registry conclusion remains valid. The imported-runtime-specific ownership and catalogue-parity requirements below are historical and are replaced by the greenfield Core and native-adapter contract in ADR 0010.

## Context

The earlier gateway-first prototype introduced a separate MCP Lab ToolRegistry and generic PermissionPolicy package. The clean-sheet review selected direct binding to one canonical MCP server through the official tunnel-client and standard MCP stdio for local agents.

The generic registry and policy package were not connected to the canonical runtime's actual registration, invocation or authorization path. Keeping them would create a second source of truth and could give a false impression that tool invocations were protected by policy code that the runtime did not call.

## Decision

- The imported canonical MCP server remains the source of truth for tool registration, names, descriptions and input schemas.
- The official MCP SDK owns protocol-level tool discovery and invocation.
- MCP Lab generates a deterministic, SHA-256-bound tool catalogue from the real server's initialize/tools/list response after source admission. This catalogue is a compatibility and audit artifact, not a second executable registry.
- Do not restore the unused generic ToolRegistry or a parallel MCP gateway in v1.
- The product is single-operator by default. Local stdio agents and the ChatGPT tunnel share the operator-configured tool surface; v1 does not claim multi-tenant user ACLs.
- Every privileged operation still requires an explicit security review. Host/Docker operations must use a narrow, named-operation helper or remain disabled; no unrestricted root, shell or Docker socket is granted to the core.
- If per-tool authorization is later required, integrate it into the canonical server's actual invocation path and test denied calls end-to-end. A disconnected policy package is not sufficient.

## Consequences

- Fewer packages and no duplicate tool registry.
- The 41/42-tool catalogue is captured from the real imported runtime, not reconstructed from copied metadata.
- Tool names and schemas are preserved through the migration; any intentional breaking change requires a separately versioned migration.
- The source-admission pipeline and negative tests become mandatory gates before privileged tools are enabled.
- Multi-user hosting, shared-instance RBAC and a general-purpose gateway are outside the first release.
