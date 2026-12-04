# ADR 0008: Greenfield modular-monolith product architecture

- Status: Accepted
- Date: 2026-12-04
- Supersedes: migration-first product framing and any implied obligation to preserve the legacy runtime topology

## Context

MCP Lab has two equal product domains: AI Infrastructure and AI Developer Platform. It is the complete replacement product for the previously installed Home Lab environment, not an extension or wrapper. The product must be self-hosted, portable, secure and easy to maintain. A migration-first architecture would make historical runtime details, host configuration and registrar counts permanent constraints, even though the current repository does not contain a qualified production runtime.

## Decision

1. Build MCP Lab as a complete greenfield replacement. It must install and operate without the previous Home Lab/Hermes system. Do not import its runtime, state, registry, inventory, credentials, paths, host identities or tunnel configuration. Legacy code and documentation are historical discovery material only; reuse requires an independently approved current product requirement and fresh tests.
2. Use a modular monolith with one canonical MCP Core and a small operator CLI.
3. Use the official MCP SDK and official OpenAI tunnel-client. Do not build a second MCP gateway, poller, session manager or response queue.
4. Use native upstream CLIs/APIs behind thin, typed adapters. Keep Beads, OpenSpec, Codebase Memory and Superpowers replaceable and independently versioned.
5. Keep Core free of a custom task database, specification engine, code indexer, message broker and agent methodology.
6. Use Docker Compose as the initial deployment/lifecycle boundary. Use profiles for Core, Developer and Infrastructure rather than separate microservices without an isolation requirement.
7. Keep host-level capabilities behind a narrow, optional helper. No unrestricted shell, root or Docker socket in Core.
8. Default to MCP STDIO and the official tunnel-client. Add Streamable HTTP only for a real client requirement; keep it loopback-only unless authentication and Host/Origin protections are qualified.
9. Maintain separate product state, secrets and upstream component pins. Each component updates and rolls back independently.

## Consequences

- The first implementation is not required to import or reproduce historical registrars, tool counts, runtime snapshots or host-specific paths.
- Old migration-specific files can be removed after reference and dependency checks.
- The Core stays small; larger native developer binaries are confined to the Developer profile.
- The platform is evaluated by clean-room and end-to-end evidence, not by compatibility with the legacy architecture.
- The old system is not a runtime dependency, bootstrap provider, registry, state store, capability oracle or acceptance environment.
- The product must be deployable on an unrelated clean Linux host using only its own pinned artifacts and operator-provided configuration.
