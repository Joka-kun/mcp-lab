# Local MCP agent integration

## Principle

A local agent is an MCP client. It launches the same canonical MCP server used by the OpenAI tunnel-client. MCP Lab does not create an agent-specific server, gateway or tool registry.

## Local stdio

Generate a standard MCP client snippet. This works after the runtime import and does not require mcp-lab setup, a Tunnel ID or an OpenAI Runtime API Key:

~~~bash
./bin/mcp-lab verify
./bin/mcp-lab agent config
~~~

The output uses the common mcpServers JSON shape and launches the stable `bin/mcp-lab server run` wrapper through the current Python interpreter. The wrapper forwards stdio to the configured server and fixes the working directory. Replacing `server.command` does not require regenerating agent configuration. Paste it into the local agent's MCP configuration. The agent does not need the Tunnel ID or Runtime API Key.

## Desktop agent -> mini-PC

For an agent running on the desktop, use SSH stdio to launch the server on the mini-PC. The remote root is mandatory because the desktop's repository path is not necessarily the mini-PC path:

~~~bash
./bin/mcp-lab agent config --ssh-target core@192.168.2.100 --remote-root /home/core/mcp-lab
~~~

This generates an MCP stdio configuration using ssh -T, BatchMode=yes and StrictHostKeyChecking=yes. It requires working SSH key authentication and a pre-approved host key in known_hosts. Remote paths are shell-quoted. No HTTP port needs to be exposed.

## Supported boundary

Any MCP-compatible agent that supports stdio can connect. Client configuration file formats differ; the generated snippet is the transport-neutral mcpServers shape and can be adapted to a client-specific wrapper if required.

Streamable HTTP is deferred. Add it only if a concrete local client cannot use stdio or SSH stdio, and only on loopback with an explicitly tested authentication boundary.

## Security

- Local agents run under the invoking OS user.
- The OpenAI Runtime API Key is not passed to local agents.
- The agent receives only the tools exposed by the selected MCP server.
- Shared credentials do not establish per-agent identity.
- Mutating and privileged tools remain governed by their existing server-side validation and confirmation requirements.
