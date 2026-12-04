# ADR 0006: Project-local Docker deployment

- Status: Accepted direction; implementation pending
- Date: 2026-12-04

## Context

The owner requires the entire MCP Lab application to be deployable in Docker from whichever project folder receives the checkout. The previous PR implementation still creates a host .venv, resolves a host-installed tunnel-client, writes config under ~/.config/mcp-lab and offers a user systemd unit. This creates host-level state and path coupling and does not meet the deployment requirement.

The mini-PC already has a working Docker Engine and Docker Compose environment. A read-only check confirmed that the existing /olympus Compose project validates and its services remain running. That project is outside this change and must not be modified.

## Decision

1. Docker Engine and the Docker Compose plugin are the only required host runtime prerequisites.
2. The host-side bin/mcp-lab becomes a thin dispatcher. It resolves the repository root from its own path and invokes Compose with an explicit project directory and deterministic project identity. It does not run Python, MCP server or tunnel-client on the host.
3. One pinned container image contains the MCP Lab CLI, canonical MCP runtime, the production MCP SDK pin, official tunnel-client v0.0.20 and pinned Gitleaks 8.30.1 for migration checks.
4. Compose provides a one-shot CLI/migration job, one long-running tunnel service and an ephemeral stdio agent job. The tunnel-client starts the canonical MCP server over stdio; no custom gateway or extra HTTP listener is introduced.
5. All application-owned mutable files live under the checkout: .state/ for config/state/logs and .secrets/ for mode-0600 secret files. Container HOME and XDG paths also resolve under .state/.
6. The Runtime API Key is mounted read-only into the tunnel container at a fixed path and referenced by file path in config. It is never copied into the image, Git or command-line literals.
7. Containers run as the invoking non-root UID/GID with a read-only root filesystem where practical, dropped capabilities and no-new-privileges. No privileged mode, host networking, Docker socket mount, host-home mount or published MCP port is allowed.
8. The Home Lab source root is mounted read-only only for the migration job. The selected checkout is the only writable migration destination.
9. Local agents use an ephemeral Compose stdio job. Remote agents use SSH stdio to invoke the same project-local launcher on the mini-PC.
10. A host-side Docker metadata guard prevents a second active container from using the same Tunnel ID. The existing in-container /proc-only guard is insufficient across container namespaces.
11. Docker Compose commands are always scoped to the checkout's project directory and identity. No global Compose operations, volume deletion or broad Docker cleanup is allowed.

## Consequences

- The repository becomes relocatable; the user can place it in a chosen project folder without changing application paths.
- The host no longer needs Python, uv, Gitleaks, tunnel-client or a user systemd unit for MCP Lab.
- Container base images and downloaded binaries must be pinned by digest/SHA-256 for supported architectures.
- Migration must be redesigned as a host-orchestrated sequence of Compose jobs; application containers must not receive the Docker socket.
- Runtime modules with hard-coded host paths or host identity values must be adapted to the project-local state/config boundary before production acceptance.
- The existing migration apply command is blocked until the containerized migration and 41/42-tool acceptance gates pass.

## Verification required

- Reproducible multi-architecture image build with pinned inputs.
- Compose config validation and isolated build.
- Non-root execution, project-local write audit and secret-mount permissions.
- No host-home, Docker socket, host-network or published MCP port.
- Read-only source mount and copy-only migration.
- Gitleaks, syntax, dependency/import and exact 41/42-tool MCP acceptance.
- Local stdio and desktop-to-mini-PC SSH stdio tests.
- No production service or router changes before a separate cutover approval.
