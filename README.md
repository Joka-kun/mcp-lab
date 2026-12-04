# MCP Lab

**One canonical MCP server, the official OpenAI tunnel-client, a small operator CLI, and standard MCP access for local agents — deployed from one project folder with Docker Compose.**

## Current status

The Docker-first deployment requirement was accepted on 2026-12-04. The current PR still contains a host-oriented implementation (host .venv, host tunnel-client, ~/.config and optional user systemd). Container support is not implemented yet.

**Do not run the existing migration apply/install/publish, install, or service-install commands until the Docker-first implementation and its acceptance tests are complete.** The migration command has not been run; production remains untouched.

See [ADR 0006](docs/adr/0006-project-local-docker-deployment.md) and the [roadmap](docs/roadmap.md).

## Target architecture

~~~text
Project folder
  bin/mcp-lab  -> thin Docker Compose dispatcher
  compose.yaml
  Dockerfile
  .state/      -> project-local config, state and logs
  .secrets/    -> project-local secret files (never committed)

Docker Compose
  CLI job       -> setup, doctor, migration, verification
  tunnel        -> official tunnel-client -> MCP server over stdio
  agent job     -> same MCP server over stdio for local agents
~~~

- The MCP server owns tools, schemas and application logic.
- The official tunnel-client owns Tunnel ID authentication, polling, response delivery and ChatGPT transport.
- Docker Compose owns application lifecycle.
- Local agents use standard MCP stdio; remote desktop clients may use SSH stdio.
- No custom gateway, second tool registry, Redis, broker, database or published MCP port is required.

The host launcher must only resolve the project directory and invoke Docker Compose. It must not run Python, the MCP server or tunnel-client on the host.

## Project-local storage

- .state/config.json: non-secret runtime configuration.
- .state/data/ and .state/logs/: mutable application state and logs.
- .secrets/runtime-api-key: Runtime API Key with mode 0600; mounted read-only into the tunnel container as /run/secrets/runtime-api-key.
- Container HOME and XDG directories point inside .state/.
- No dependency on the caller's home directory or a fixed checkout path.

## Security boundary

- Containers run as the invoking non-root UID/GID.
- Read-only container root filesystem where practical, dropped capabilities and no-new-privileges.
- No privileged containers, host networking, Docker socket mount or public MCP port.
- The Home Lab source tree is mounted read-only only for the migration job.
- Tunnel credentials are never placed in Git, command-line literals, image layers or ordinary environment files.

## Target operator workflow

The following is the intended command surface; it becomes usable after the Docker implementation lands:

~~~bash
./bin/mcp-lab install
./bin/mcp-lab migrate-home-lab --check
./bin/mcp-lab migrate-home-lab --apply --publish
./bin/mcp-lab setup --tunnel-id tunnel_0123456789abcdef0123456789abcdef
./bin/mcp-lab tunnel doctor
./bin/mcp-lab tunnel start
./bin/mcp-lab tunnel status
~~~

The migration remains copy-only. It must preserve the original source and pass source parity, Gitleaks, syntax, dependency, MCP initialize/tools/list (41/42 tools), and catalogue-hash acceptance before publication.

## Replace the MCP server later

The local config contains the Tunnel ID, a Runtime API Key file reference and the server argv. Replacing the server changes only the server command. The tunnel identity and ChatGPT connector remain unchanged.

The candidate server must pass initialize, tools/list and input-schema checks before the binding is saved. This protocol check calls no tools.

## Local agents

Local agents launch the same canonical MCP server through an ephemeral Compose stdio job. They do not need the OpenAI tunnel or its Runtime API Key. A desktop agent may use SSH stdio to launch the same Compose job on the mini-PC.

## Documentation

- [Roadmap](docs/roadmap.md)
- [Architecture](docs/architecture.md)
- [Current runtime baseline](docs/architecture/current-runtime-baseline.md)
- [Deployment](docs/deployment.md)
- [Tunnel setup](docs/tunnel-setup.md)
- [Local agents](docs/local-agents.md)
- [Migration and source admission](docs/migration.md)
- [Recovery and rollback](docs/recovery-and-rollback.md)
- [Architecture decisions](docs/adr/)
