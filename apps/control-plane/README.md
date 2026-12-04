# MCP Lab operator CLI

The CLI is intentionally thin. It stores a Tunnel ID, a local Runtime API Key reference and one MCP server argv. It delegates tunnel authentication, protocol handling and transport to the official tunnel-client.

Main commands:
- mcp-lab setup --tunnel-id ... — hidden API-key prompt and local config creation.
- mcp-lab verify — read-only MCP initialize/tools/list check using the pinned runtime SDK.
- mcp-lab tunnel doctor / mcp-lab tunnel run — official tunnel-client wrapper.
- mcp-lab server set --command "python /path/to/server.py" — verify the candidate through MCP initialize/tools/list, then replace the local server binding only on success.
- mcp-lab agent config — standard MCP stdio client configuration.
- mcp-lab service install — create an optional user systemd unit with pinned absolute Python and tunnel-client paths; it does not start it.
- mcp-lab migrate-home-lab --apply --install --publish — selector-gated runtime import.

The CLI never stores a literal API key in JSON or passes it as a literal command argument. The key is held in a mode-0600 file or referenced through an environment variable. The systemd service requires a file: reference because a user service does not inherit an interactive shell environment.
