# Deployment

MCP Lab deploys as a user-owned Python runtime plus the official tunnel-client.

## Initial setup

~~~bash
./bin/mcp-lab install
./bin/mcp-lab setup --tunnel-id <TUNNEL_ID>
./bin/mcp-lab tunnel doctor
./bin/mcp-lab service install
~~~

mcp-lab service install writes a user systemd unit with resolved absolute Python and tunnel-client paths but does not start it. Use a file: Runtime API Key reference for systemd; env: references are not inherited from the interactive shell. Before enabling or restarting, MCP Lab checks /proc for other tunnel-client processes. A process with the same Tunnel ID or an unknown profile-based identity blocks the operation. MCP Lab never stops or kills another process.

~~~bash
./bin/mcp-lab service enable
./bin/mcp-lab service status
~~~

## Replacement

mcp-lab server set --command "python /path/to/server.py" first launches the candidate and verifies MCP initialize/tools/list; only then does it atomically replace the local server argv. A failed check leaves the old binding untouched. Restart the user service after successful verification.

## Boundaries

- No root install is required for the CLI or user service.
- No inbound firewall rule is needed for the OpenAI tunnel.
- Do not install a second tunnel-client for the same Tunnel ID.
- Keep existing tunnel profiles untouched.
- Production cutover and rollback are separate from repository migration.
