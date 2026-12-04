# OpenAI Secure MCP Tunnel setup

## Responsibility split

The official tunnel-client owns tunnel authentication, polling, response delivery and MCP transport binding. MCP Lab stores the Tunnel ID, a Runtime API Key reference and the local MCP server command. It does not implement the tunnel protocol.

The normal runtime requires:
1. Tunnel ID.
2. Runtime API Key.
3. One MCP main-channel command or URL.

Do not use an Admin API Key for the long-running tunnel daemon.

## First setup

After the runtime has been imported and its virtual environment installed:

~~~bash
./bin/mcp-lab setup --tunnel-id tunnel_0123456789abcdef0123456789abcdef
./bin/mcp-lab config validate
./bin/mcp-lab tunnel doctor
~~~

The setup command prompts for the Runtime API Key without echoing it and writes it to ~/.config/mcp-lab/runtime-api-key with mode 0600. The local JSON config stores only a file reference. Alternatively, set CONTROL_PLANE_API_KEY and pass --api-key-ref env:CONTROL_PLANE_API_KEY.

The CLI invokes the official tunnel-client using its native --control-plane.tunnel-id, --control-plane.api-key and --mcp.command flags. Native flags and configuration precedence are owned by tunnel-client.

## ChatGPT connector

Configure the ChatGPT MCP connector once and select the same Tunnel ID. The runtime identity does not change when the local server command changes.

The runtime daemon and ChatGPT connector need Tunnels Read + Use permission. Tunnel CRUD requires a separate admin permission and key; it is not needed for normal runtime.

## Replacing the MCP server

~~~bash
./bin/mcp-lab server set --command "/opt/new-mcp/.venv/bin/python /opt/new-mcp/server.py"
./bin/mcp-lab tunnel doctor
systemctl --user restart mcp-lab-tunnel.service
~~~

server set launches the candidate and verifies MCP initialize, tools/list and input schemas before saving the new command. A failed check leaves the old binding untouched; no tools are called automatically. Any business-specific read-only smoke test is separate. The Tunnel ID, Runtime API Key reference and ChatGPT connector remain unchanged.

## Single-instance and request limits

- Stdio supports one active tunnel-client process per Tunnel ID. Stop the old process before starting the new one.
- Hosted requests have a 120-second deadline. Tool execution deadlines must leave room for transport and queue overhead.
- The hosted serialized request/response limit is 10 MiB. Keep tool outputs bounded.
- Use tunnel-client doctor --explain before starting the runtime.
- Check /healthz, /readyz and MCP discovery after startup.

## Existing profile safety

- Do not overwrite homelab2 or homelab.
- MCP Lab uses its own local config and passes native tunnel-client flags.
- Do not run MCP Lab and the old tunnel service concurrently with the same Tunnel ID.
- The CLI's service enable/restart commands inspect active tunnel-client processes. A process using the same Tunnel ID, or one whose Tunnel ID cannot be established (for example a profile-based launch), blocks the operation. MCP Lab never kills an existing process.
- The generated systemd unit pins the resolved absolute Python interpreter and tunnel-client paths. User services require a file: API-key reference; env: references are for foreground commands.

Official references:

- https://github.com/openai/tunnel-client/blob/master/docs/configuration.md
- https://github.com/openai/tunnel-client/blob/master/docs/end-user-guide.md
- https://github.com/openai/tunnel-client/blob/master/docs/connectors.md
- https://chatgpt.com/#settings/Connectors
