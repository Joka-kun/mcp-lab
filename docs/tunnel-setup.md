# OpenAI Secure MCP Tunnel setup

## Responsibility split

The official tunnel-client owns tunnel authentication, polling, response delivery and MCP transport binding. MCP Lab stores the Tunnel ID, a Runtime API Key file reference and the local MCP server command. It does not implement the tunnel protocol.

The tunnel-client and MCP server run inside the project-scoped Docker Compose service. The host does not need a tunnel-client binary or Python runtime.

## First setup

After Docker-first support is implemented:

~~~bash
./bin/mcp-lab install
./bin/mcp-lab setup --tunnel-id tunnel_0123456789abcdef0123456789abcdef
./bin/mcp-lab config validate
./bin/mcp-lab tunnel doctor
~~~

The setup command prompts for the Runtime API Key without echoing it and writes it to .secrets/runtime-api-key under the project directory with mode 0600. The non-secret config is stored in .state/config.json and refers to the mounted container path file:/run/secrets/runtime-api-key.

The tunnel service mounts the secret read-only. Do not place the key in Git, a Dockerfile, image layer, command-line literal or ordinary .env file. Do not use an Admin API Key for the long-running tunnel daemon.

## ChatGPT connector

Configure the ChatGPT MCP connector once and select the same Tunnel ID. The runtime identity does not change when the local server command changes.

The runtime daemon and ChatGPT connector need Tunnels Read + Use permission. Tunnel CRUD requires a separate admin permission and key; it is not needed for normal runtime.

## Starting and stopping

The tunnel is a Compose service scoped to this checkout:

~~~bash
./bin/mcp-lab tunnel start
./bin/mcp-lab tunnel status
./bin/mcp-lab tunnel logs
./bin/mcp-lab tunnel stop
~~~

No user systemd unit is installed. The host launcher must check Docker metadata for an existing active tunnel container using the same Tunnel ID before starting this project. It must never stop or kill a container owned by another project.

## Replacing the MCP server

~~~bash
./bin/mcp-lab server set --command "/workspace/.state/venv/bin/python /workspace/runtime/server.py"
./bin/mcp-lab tunnel doctor
./bin/mcp-lab tunnel restart
~~~

The final container path and command will be set by the Docker implementation. The candidate must pass MCP initialize, tools/list and input-schema checks before saving. A failed check leaves the previous binding untouched; no tools are called automatically. The Tunnel ID, Runtime API Key reference and ChatGPT connector remain unchanged.

## Limits and safety

- Use one active tunnel-client process per Tunnel ID for the stdio binding.
- Hosted requests have a 120-second deadline; tool deadlines must leave room for transport and queue overhead.
- Keep outputs bounded by the hosted request/response limit.
- Never expose an MCP port to the LAN or public internet.
- Existing homelab and homelab2 profiles remain untouched.
- The initial container baseline remains tunnel-client v0.0.20; v0.0.22 is not promoted without isolated qualification.

Official references:

- https://github.com/openai/tunnel-client/blob/master/docs/configuration.md
- https://github.com/openai/tunnel-client/blob/master/docs/end-user-guide.md
- https://github.com/openai/tunnel-client/blob/master/docs/deployment/docker.md
- https://github.com/openai/tunnel-client/blob/master/docs/connectors.md
- https://chatgpt.com/#settings/Connectors
