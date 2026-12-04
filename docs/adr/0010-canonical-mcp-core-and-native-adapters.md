# ADR 0010: One canonical MCP Core with native CLI adapters

- **Status:** Accepted
- **Date:** 2026-12-04

## Context

MCP Lab needs one coherent MCP product surface for ChatGPT and local agents. Its mandatory Developer Ecosystem components already provide native CLIs or agent skills. A generic MCP gateway or full proxy of every upstream MCP tool would duplicate routing and protocol surface without adding product-specific value.

## Decision

- Implement one canonical MCP Lab server using the official MCP SDK.
- The Core owns MCP Lab-specific tool schemas, authorization, validation, bounded execution, audit, configuration and readiness.
- Call Beads, OpenSpec and Codebase Memory through their native CLI/API interfaces using fixed executables, argv arrays, explicit working directories, environment allowlists, timeouts and output limits.
- Use Codebase Memory's native CLI mode for indexing and graph operations; do not proxy its full MCP catalogue by default.
- Install Superpowers into supported agent harnesses as skills/plugins. Do not expose it as a background MCP service.
- The official OpenAI tunnel-client connects ChatGPT to the canonical Core. Local agents connect through stdio; remote agents use SSH stdio.
- Streamable HTTP is deferred until a real client requirement is demonstrated and then must be authenticated and narrowly bound.
- Do not add Docker MCP Gateway, MCPHub, ToolHive vMCP, ContextForge or agentgateway to the default product.

## Security

- No arbitrary shell command input.
- No root, privileged mode, host networking or unrestricted Docker socket in the Core.
- Infrastructure mutations cross a separately scoped host/remote helper and require explicit confirmation.
- Every subprocess has a bounded timeout, output cap and deterministic error mapping.

## Consequences

- One stable product MCP endpoint without a second generic gateway.
- Upstream algorithms and storage remain upstream-owned.
- The Core remains small and replaceable; individual developer components can be updated or rolled back independently.
