# Architecture

## Decision

MCP Lab is a modular monolith with one canonical MCP server, the official OpenAI tunnel-client and a thin operator CLI. Docker Compose is the application deployment and lifecycle boundary.

The MCP server owns tools, schemas and application logic. The official tunnel-client owns tunnel authentication, polling, response delivery and ChatGPT transport. Local agents connect directly to the same MCP server over standard MCP stdio.

## Runtime topology

~~~text
Host
  Docker Engine + Compose
  bin/mcp-lab (thin dispatcher only)
       |
       v
Project-local Compose project
  CLI job -------- setup / doctor / migration / verify
  tunnel service - official tunnel-client
                       | stdio
                       v
                   canonical MCP server
                       ^
                       |
  agent job --------- stdio MCP clients
~~~

No custom gateway, agent-runtime process, database, Redis, message broker, UI or HTTP listener is required for the initial architecture.

## Host/container boundary

| Component | Owns | Must not own |
|---|---|---|
| Host launcher | Resolve this checkout's root; invoke Compose with an explicit project directory and project identity | Python execution, MCP server, tunnel-client, application state |
| Docker Compose | Build, start, stop and inspect only this project | Other Compose projects or global Docker cleanup |
| CLI container | Setup, config, migration, diagnostics and verification | Host Python, host HOME, Docker socket |
| Tunnel container | Official tunnel-client and its stdio MCP child | A second MCP implementation or another tunnel process for the same Tunnel ID |
| Agent job | An ephemeral stdio MCP client/server process | OpenAI Runtime API Key or a separate gateway |

The launcher must not depend on the caller's current working directory. It resolves the repository root from its own location and passes that root explicitly to Docker Compose. The Compose project identity must be deterministic and scoped to this checkout.

## Project-local filesystem contract

All application-owned writable files stay under the selected project folder:

- .state/config.json: non-secret config.
- .state/data/: mutable application state.
- .state/logs/: application logs.
- .state/home/ and XDG paths: container home/config/cache paths.
- .secrets/runtime-api-key: Runtime API Key, mode 0600.

The tunnel container receives the secret as a read-only file at /run/secrets/runtime-api-key; the config stores only the file reference file:/run/secrets/runtime-api-key. Setup may write the project-local secret directory; normal runtime containers must not.

The container must not write to /root, the host user's home, global ~/.config, or an unrelated project directory. Runtime modules with fixed absolute state paths must be adapted to a project-local configurable state root before production use.

## Container security

- Run as the invoking host UID/GID, never as container root.
- Use a read-only container root filesystem where practical; mount only explicit project-local writable directories and a bounded temporary filesystem.
- Drop Linux capabilities and enable no-new-privileges.
- Do not use privileged mode, host networking, a Docker socket mount or public MCP ports.
- Do not mount the whole host home directory.
- Mount the existing Home Lab source root read-only and only into the migration job.
- Keep secrets out of images, Git, logs, command-line literals and ordinary .env files.

The host wrapper may inspect Docker metadata to prevent a second active container from using the same Tunnel ID. The old in-container /proc-only guard is not sufficient across container namespaces.

## Replaceable server binding

Local configuration contains only:
- Tunnel ID;
- Runtime API Key file reference;
- MCP server command as an argv array.

The official tunnel-client receives the configured server command. Replacing server.command must not change the Tunnel ID, Runtime API Key reference or ChatGPT connector.

A replacement server must pass initialize, tools/list and input-schema checks before the binding is saved. This protocol check calls no tools. Business-specific read-only smoke calls remain a separate, explicitly selected acceptance step.

## Local-agent interoperability

Stdio is the default transport because it requires no listening port. Generated local-agent entries launch an ephemeral Compose job that starts the same canonical server and forwards stdin/stdout. Changing server.command must not invalidate saved agent configuration.

For an agent on another LAN host, use SSH stdio to launch the same Compose job on the mini-PC. The remote project root is explicit; no HTTP port is opened.

The OpenAI tunnel is not required for local agents. They do not receive the Runtime API Key.

## Runtime and dependency boundary

- Existing production MCP SDK remains pinned to v1.30.0 until the exact imported 41/42-tool runtime is qualified.
- MCP SDK v2.3.0 remains an isolated candidate.
- The installed OpenAI tunnel-client v0.0.20 remains the initial container baseline; v0.0.22 remains a candidate pending isolated qualification.
- Pin container base images and downloaded binaries by immutable digest/SHA-256 for each supported architecture.
- The Gitleaks version remains pinned at 8.30.1 and runs inside the migration container.

## Migration boundary

The migration job receives the canonical Home Lab source root as a read-only mount and the selected repository folder as its only writable source destination. It copies only the selector-approved runtime inputs, preserves the original source, and does not import indexes, registries, databases, secrets, logs or service state.

The migration must be redesigned so dependency installation, syntax/security checks and MCP acceptance run in containers. Do not mount the Docker socket into an application container to orchestrate its own build.

## Implementation status

The Docker-first direction is accepted, but the current PR implementation is still host-oriented. It still creates a host .venv, uses host ~/.config paths and generates an optional user systemd unit. Those paths are not approved for deployment and must be replaced before migration. See [ADR 0006](adr/0006-project-local-docker-deployment.md).

## Deferred

Distributed agent orchestration, memory services, multi-tenant administration, REST/gRPC federation, A2A, database/Redis, a web UI and per-agent identity are not MVP requirements.
