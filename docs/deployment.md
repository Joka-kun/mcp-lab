# Deployment

MCP Lab deploys as a user-owned Python runtime plus the official tunnel-client.

## Initial setup

~~~bash
./bin/mcp-lab install
./bin/mcp-lab setup --tunnel-id <TUNNEL_ID>
./bin/mcp-lab tunnel doctor
./bin/mcp-lab service install
~~~

mcp-lab service install writes a user systemd unit but does not start it. Stop any existing tunnel-client instance for the same Tunnel ID before enabling the new unit:

~~~bash
./bin/mcp-lab service enable
./bin/mcp-lab service status
~~~

## Replacement

mcp-lab server set --command "python /path/to/server.py" changes only the local server argv. Restart the user service after the replacement server passes MCP checks.

## Boundaries

- No root install is required for the CLI or user service.
- No inbound firewall rule is needed for the OpenAI tunnel.
- Do not install a second tunnel-client for the same Tunnel ID.
- Keep existing tunnel profiles untouched.
- Production cutover and rollback are separate from repository migration.
