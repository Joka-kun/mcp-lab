# Local MCP agents

A local agent is an MCP client. It launches the same canonical MCP server used by the OpenAI tunnel-client. MCP Lab does not create an agent-specific server, gateway or tool registry.

## Status

The Docker-first Compose job and config generator are implemented. The canonical runtime has not yet been imported, so the generated stdio command is not yet ready for an end-to-end handshake. Complete the two-phase runtime migration and 41/42-tool acceptance first.

## Local agent configuration

After runtime acceptance, run:

~~~sh
./bin/mcp-lab agent config
~~~

The generated standard MCP client entry uses the absolute project launcher path `bin/mcp-lab` with arguments `server run`. The launcher sets the same project identity, UID/GID and image tag as install, checks that the image exists, and invokes Compose without an explicit build during the stdio session. It launches an ephemeral non-root container with stdin/stdout attached. It does not require the OpenAI Runtime API Key and does not expose an HTTP port.

The agent container runs code from the built image and sees project-local state plus its explicitly mounted server credentials. The checkout itself is not mounted. After changing code, rebuild with `./bin/mcp-lab install` before launching an agent. Compose injects only server-specific variables from `.secrets/server.env` and mounts `.secrets/server/` read-only at `/run/secrets/server`. The OpenAI Runtime API Key at `.secrets/runtime-api-key` is not mounted into the agent. There is no Docker socket, host network or privileged mode. It starts the canonical server command from `.state/config.json`.

## Remote agent over SSH stdio

For a local agent on another machine, the generated config can use the project's host launcher over SSH:

~~~sh
./bin/mcp-lab agent config --ssh-target operator@server.example --remote-root /srv/mcp-lab
~~~

The remote project must already be installed and accepted at the exact remote root. The command uses SSH stdio with BatchMode and strict host-key checking. It does not open a port or require the remote agent to know the OpenAI Runtime API Key.

Do not register the config until the runtime import and protocol acceptance have passed. A successful config-generation test is not a substitute for a live MCP initialize/tools/list handshake.

See [the secrets model](secrets.md) for the separation between server credentials and the OpenAI tunnel key.

For an installed, qualified runtime, `./bin/mcp-lab verify` discovers the actual catalogue without assuming a fixed number of tools. An optional `--expected-count N` accepts any exact count from 0 to 4096. The 41/42-tool restriction belongs only to the maintainer migration qualification, not ordinary installations. Discovery does not execute tools or prove their functional readiness.

`./bin/mcp-lab server set --command '…'` runs the discovery check in the existing agent container, not the credential-bearing operator CLI. It can initialize a server-only binding even when the canonical runtime has not been imported, provided the alternative executable and its dependencies are installed in the image. Only trusted candidate code should be selected: discovery starts a process, with access to agent state and server-specific credentials; it is not an execution sandbox. Existing bindings remain unchanged on verification failure. No tunnel is restarted automatically.

Server launch and discovery verification share the same strict configuration loader. Only a genuinely absent config permits the canonical runtime fallback; malformed, inaccessible, symlinked or non-regular configuration files fail instead of silently checking a different server. Verification resolves the configured executable exactly as local stdio launch does.

SSH config generation only constructs the remote launcher command; it no longer reads or requires a local runtime or local configuration. The remote installation still must be qualified. `--remote-root` without `--ssh-target` is rejected.

The host launcher uses explicit command dispatch and one project-local configuration. Global `--config` overrides are internal-only, not a supported launcher option; unknown commands/options are rejected rather than forwarded to the credential-bearing CLI. Local `server run`, `server set` and `verify` also refuse the tunnel-secret container context. This does not isolate a server started by the official tunnel-client from its own tunnel container.

Local stdio launch and discovery now share the same child environment filtering: the default tunnel key variable, the configured `env:` key reference and the tunnel-client override are removed, while server-specific variables remain. This is defense in depth, not a sandbox or permission to store tunnel keys in `server.env`.
