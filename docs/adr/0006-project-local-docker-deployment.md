# ADR 0006: Project-local Docker deployment

- Status: Accepted; current Core packaging baseline qualified, full product lifecycle pending
- Date: 2026-12-04
- Updated: 2026-12-05

## Context

MCP Lab is a standalone replacement platform that must be deployable in Docker from any user-selected project directory. It must not depend on a previously installed MCP/Home Lab runtime, host-global developer tools, project registry, service manager, configuration or credentials.

The product should have the smallest practical host prerequisite surface and own its configuration, state, secrets, runtime, tunnel-client and component lifecycle.

## Decision

1. Docker Engine and Docker Compose plugin v2 are the only required host runtime prerequisites for the current Linux deployment. The operator runs as a normal non-root user; MCP Lab never retries through sudo.
2. The POSIX `bin/mcp-lab` launcher resolves the repository root from its own path and invokes Compose with an explicit project directory and deterministic project identity. It does not run Python, the MCP server or tunnel-client on the host.
3. The current Core image contains the canonical MCP server, operator CLI, pinned Python runtime dependencies and official OpenAI tunnel-client. There is one product MCP server; no second gateway or custom session/response broker.
4. Compose contains three project-scoped services: one-shot CLI, long-running tunnel-client and ephemeral STDIO agent. Migration/stager/maintenance/candidate services are not part of the product.
5. All mutable application state and credentials are project-local: `.state/` for configuration/state/logs and `.secrets/` for operator-supplied credentials. The product never imports configuration, secrets, project inventories or runtime state from a previous system.
6. The Runtime API Key is mounted read-only into the tunnel container and referenced by file path. Server-only environment/file credentials are separately scoped. The local agent never receives the OpenAI Runtime API Key.
7. Containers run non-root with read-only root filesystems, dropped capabilities, `no-new-privileges` and bounded tmpfs. No privileged mode, host networking, Docker socket mount, host-home mount or published MCP port is allowed.
8. Compose project names and image tags are scoped to the resolved checkout path. No fixed container names, global Compose operations, volume deletion or broad Docker cleanup are allowed.
9. Bind mounts use explicit `create_host_path: false`; an absent state/secret path must fail closed instead of silently creating a host directory with unintended ownership or permissions.
10. Remote hosts, routers, Docker engines and repositories are operator-defined targets. Their endpoints and credentials are configured explicitly and are not used as sources of MCP Lab architecture or state.

## Consequences

- The checkout can be placed in any user-selected project directory without machine-specific path edits.
- The host does not need Python, uv, Gitleaks, tunnel-client, systemd units or a globally installed MCP server.
- Every installation owns its own project-local configuration, state, secrets, Compose identity and tunnel-client lifecycle.
- The Core image remains small; Beads, OpenSpec and Codebase Memory are installed only in the Developer profile, and Superpowers is configured through supported agent-native plugin mechanisms.
- A clean installation is the baseline. There is no required import or migration of old runtime modules, tool registries, databases, credentials or host-specific paths.
- Full replacement is not release-complete until clean-room install, Developer and Infrastructure workflows, authorization, backup/restore and rollback have passed.

## Verification

- CI #581 / Secret Scan #934 passed on commit `0a79cd3`: unit, MCP STDIO, standalone-replacement OpenSpec, image build/smoke and Compose credential/mount-isolation gates.
- Runtime image measured 68,579,388 bytes; exact-file Docker build context measured 87.65 kB.
- The final image contains no pip/ensurepip or Gitleaks binary and admits no synthetic CI probe files.
- Still required: clean-room install on supported Linux hosts, full arm64 image smoke test, ChatGPT tunnel E2E, Developer profile E2E, Infrastructure authorization, backup/restore/update/rollback and performance baselines.
