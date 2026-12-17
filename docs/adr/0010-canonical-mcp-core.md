# ADR 0010: One canonical MCP Core with bounded native adapters

- **Status:** Accepted
- **Date:** 2026-12-05

## Decision

- Implement one canonical MCP Lab server using the official MCP SDK.
- Keep the Core small; the actual server implementation is the only executable tool registry.
- Expose MCP Lab-owned status, capability and authorization behavior through first-party tools.
- Invoke Beads, OpenSpec and Codebase Memory through native interfaces using fixed executables, structured argv, explicit cwd, environment allowlists, timeouts, output caps and cancellation.
- Install Superpowers into supported agent harnesses; it is not a daemon.
- Use the official OpenAI tunnel-client for ChatGPT and standard stdio/SSH stdio for local/remote agents.
- Do not add a generic gateway, second registry, broker, service mesh or database by default.
- Streamable HTTP and multi-channel composition require a tested client requirement before adoption.

## Security

No arbitrary shell input, unrestricted root, raw Docker socket or broad host mounts in Core. Infrastructure mutations cross a separate least-privilege helper and require explicit confirmation.
