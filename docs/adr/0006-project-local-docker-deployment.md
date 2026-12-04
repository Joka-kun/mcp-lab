# ADR 0006: Project-local Docker deployment

- Status: Accepted; Docker-first baseline implemented, server host and runtime-migration qualification pending
- Date: 2026-12-04

## Context

The owner requires the entire MCP Lab application to be deployable in Docker from whichever project folder receives the checkout. The earlier host-oriented CLI/systemd/venv implementation has been removed from the active branch. The current implementation keeps the operator CLI, tunnel-client and migration checks in project-scoped containers.

The server host already has a working Docker Engine and Docker Compose environment. A read-only check confirmed that the existing /olympus Compose project validates and its services remain running. That project is outside this change and must not be modified.

## Decision

1. Docker Engine and the Docker Compose plugin are the only required host runtime prerequisites.
2. The host-side bin/mcp-lab becomes a thin dispatcher. It resolves the repository root from its own path and invokes Compose with an explicit project directory and deterministic project identity. It does not run Python, MCP server or tunnel-client on the host.
3. Images are split by responsibility: runtime includes CLI/Python, the official tunnel-client and admitted runtime; maintenance/migration includes CLI/Python, pinned Gitleaks and offline admission tooling but no tunnel-client; candidate is built separately from the exact admitted snapshot. Build-only uv never enters a product image.
4. Compose provides one-shot CLI, read-only migrator and copy-only stager jobs, one long-running tunnel service and an ephemeral stdio agent job. The tunnel-client starts the canonical MCP server over stdio; no custom gateway or extra HTTP listener is introduced. Candidate image builds use a named BuildKit context and fail closed on manifest mismatch.
5. All application-owned mutable files live under the checkout: .state/ for config/state/logs and .secrets/ for credentials. Container HOME and XDG paths also resolve under .state/. The OpenAI Runtime API Key, server environment file and server file credentials are separate.
6. The OpenAI Runtime API Key is mounted read-only into the tunnel container at a fixed path and referenced by file path in config. Server-only variables from .secrets/server.env are injected into CLI/tunnel/agent; file credentials from .secrets/server/ are mounted read-only for tunnel and agent. The local agent never receives the OpenAI Runtime API Key.
7. Containers run as the invoking non-root UID/GID with a read-only root filesystem where practical, dropped capabilities and no-new-privileges. No privileged mode, host networking, Docker socket mount, host-home mount or published MCP port is allowed.
8. The migrator preflight is read-only. The separate stager may write only a unique `.migration/candidate-*` directory after preflight; it cannot replace `runtime/`, modify source/deployed trees or publish Git. Candidate qualification is a separate build/verify step.
9. Local agents use an ephemeral Compose stdio job with server-only env/file secrets. They never receive the OpenAI Runtime API Key. Remote agents use SSH stdio to invoke the same project-local launcher on the server host.
10. The host launcher checks Compose Tunnel ID labels and visible host process arguments before start/restart. Unknown or duplicate Tunnel IDs cause a fail-closed refusal; the launcher never kills or stops another project's process.
11. Docker Compose commands, project name and image tag are scoped to the resolved checkout path. No fixed container names, global Compose operations, volume deletion or broad Docker cleanup are allowed.

## Consequences

- The repository becomes relocatable; the user can place it in a chosen project folder without changing application paths.
- The host no longer needs Python, uv, Gitleaks, tunnel-client or a user systemd unit for MCP Lab.
- Container base images and downloaded binaries must be pinned by digest/SHA-256 for supported architectures.
- Preflight is read-only; the copy-only stager is isolated to `.migration/`; candidate build and offline discovery are separate. No stage can promote or overwrite the active runtime. Real-source parity and exact 41/42-tool acceptance remain release gates.
- Runtime modules with hard-coded host paths or host identity values must be adapted to the project-local state/config boundary before production acceptance.
- The existing migration apply command is blocked until the containerized migration and 41/42-tool acceptance gates pass.

## Verification required

- Reproducible multi-architecture image build with pinned inputs.
- Compose config validation and isolated build.
- Non-root execution, project-local write audit and secret-mount permissions.
- No host-home, Docker socket, host-network or published MCP port.
- Read-only preflight and inactive copy-only staging are implemented and covered by tests. Candidate rejection is exercised with a deliberately wrong manifest digest; real admitted-source candidate build, exact 41/42-tool acceptance and explicit GitHub publication remain pending.
- Gitleaks, syntax, dependency/import and exact 41/42-tool MCP acceptance.
- Local stdio and remote-client-to-server SSH stdio tests.
- No production service or router changes before a separate cutover approval.


## Implementation snapshot

- Dockerfile pins Python 3.12.16 and uses one stdlib-only checksum-verifying archive fetcher for tunnel-client v0.0.20 and Gitleaks 8.30.1; only runtime receives tunnel-client, only maintenance/migration receives Gitleaks.
- Compose defines project-scoped CLI, tunnel, agent and read-only migrator jobs. The image tag is unique per checkout.
- The host launcher is shell-only, rejects root/sudo execution and keeps config, OpenAI key, server env/file secrets, state and logs under the selected project folder.
- CI #106 passed 41 tests, Compose validation and linux/amd64 image build/smoke checks; Secret scan #240 passed (historical baseline).
- CI #327 / Secret scan #678 passed: 144 unit tests, 16 pinned MCP SDK stdio tests, SDK 2.3.0 grouped/stdio/HTTP compatibility probe, both image builds, Compose isolation, lock reproducibility and candidate-context rejection.
- CI #332 / Secret scan #683 passed: 149 unit tests, 16 pinned MCP SDK stdio tests, both image builds and Compose credential isolation; private config/secret writes reject symlinked ancestors and unsafe writable directories.
- CI #339 / Secret scan #690 passed: 150 unit tests, 16 pinned MCP SDK stdio tests, both images, Compose isolation, lock reproducibility, Linux amd64/arm64 wheel probes, candidate rejection and executable-mode regression tests. The build-only dependency input is excluded from the runtime image.
- Not yet qualified: server host image install, arm64 build, runtime import, exact MCP acceptance, live tunnel doctor/start and production cutover.

See [the detailed secrets model](../secrets.md).
