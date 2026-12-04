# ADR 0007: Each native component owns its tool contracts

- **Status:** Accepted for the Greenfield architecture.
- **Date:** 2026-12-04.
- **Supersedes:** The unused parallel registry/auth prototype from the gateway-first branch.

## Context

A generic MCP Lab ToolRegistry and PermissionPolicy would duplicate tool definitions and risk implying that authorization is enforced when it is not connected to the actual invocation path.

The Greenfield product also integrates independent upstream components. Beads, OpenSpec, Codebase Memory and Superpowers do not share one runtime or one tool schema model.

## Decision

- The first-party MCP Lab Core owns registration, names, descriptions, input schemas and invocation behavior for MCP Lab-owned tools only.
- Each upstream MCP server owns its native tool contracts.
- Native CLI tools remain CLI tools; agent skills remain skills. Do not manufacture an MCP server for every integration.
- The official MCP SDK owns protocol-level discovery and invocation for each MCP server.
- MCP Lab may maintain a declarative capability manifest for component version, prerequisites, health, permissions and lifecycle. This manifest is metadata, not a second executable tool registry.
- Any first-party adapter must call the upstream native interface and must not reimplement its domain engine.
- Authorization must be enforced in the actual tool invocation path. A disconnected policy package is not sufficient.
- The product is single-operator by default. It does not claim multi-tenant RBAC.
- Privileged operations remain disabled until a narrow, named-operation boundary is implemented and tested.

## Consequences

- No duplicate global tool registry.
- The Core remains small.
- Upstream components can be updated or replaced independently.
- MCP Lab can expose a native upstream server directly or through an explicit adapter when a client limitation requires it.
- Tool discovery and integration tests must validate the actual endpoint used by the client.
