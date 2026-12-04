# Deployment

## Deployment contract

MCP Lab must run from any directory into which the repository is placed. The checkout directory is the project boundary and the source of truth for application-owned files.

The host prerequisites are Docker Engine and the Docker Compose plugin. Python, uv, Gitleaks and tunnel-client are container dependencies; they must not be installed or invoked as host application runtimes.

**Implementation status: HOLD.** The current PR still has host-based .venv, ~/.config and user-systemd code. Do not run the old install/service/migration apply commands until the Docker implementation is complete.

## Project-local layout

~~~text
mcp-lab/
  bin/mcp-lab             # host-side Compose dispatcher only
  compose.yaml
  Dockerfile
  runtime/                # imported canonical MCP runtime
  apps/                   # operator CLI source
  .state/                 # config, mutable data, logs and container HOME
  .secrets/               # mode-0600 secret files; never committed
~~~

The state and secret directories are created under the checkout. The launcher resolves the project root from its own location and always supplies an explicit Compose project directory. It must not rely on the caller's current directory or write under /root.

## Target operator workflow

After the container implementation lands, the intended workflow is:

~~~bash
./bin/mcp-lab install
./bin/mcp-lab setup --tunnel-id tunnel_0123456789abcdef0123456789abcdef
./bin/mcp-lab config validate
./bin/mcp-lab tunnel doctor
./bin/mcp-lab tunnel start
./bin/mcp-lab tunnel status
~~~

The long-running tunnel is a Compose service. Stop, status and logs operations are scoped to this project's Compose identity. No user systemd unit is installed.

## Container requirements

- Non-root UID/GID matching the project owner.
- Project-local writable mounts only.
- Runtime API Key mounted read-only into the tunnel service.
- Read-only source mount for migration.
- No host network, privileged mode, Docker socket or published MCP port.
- Container images and downloaded binaries pinned by digest/SHA-256.
- No writes to global host config, home directories or unrelated project roots.

Docker Engine's own image/layer cache remains managed by Docker; application config, secrets, state and logs remain inside the selected project folder.

## Replacement and rollback

A replacement MCP server is verified inside the container before its command is persisted. The old tunnel identity remains unchanged. Production cutover and rollback are separate from repository migration and require explicit acceptance.
