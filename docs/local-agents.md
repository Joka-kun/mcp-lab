# Local MCP agent integration

## Principle

A local agent is an MCP client. It launches the same canonical MCP server used by the OpenAI tunnel-client. MCP Lab does not create an agent-specific server, gateway or tool registry.

## Local stdio

After Docker-first support is implemented, generate a standard MCP client snippet:

~~~bash
./bin/mcp-lab verify
./bin/mcp-lab agent config
~~~

The generated command uses Docker Compose to launch an ephemeral, non-root container with stdio attached. It resolves the project root explicitly, so the client does not depend on its current working directory. The container starts the configured canonical server and forwards stdin/stdout; no HTTP port is opened.

Local-agent access does not require MCP Lab tunnel setup, a Tunnel ID or an OpenAI Runtime API Key. The secret directory is not mounted into the agent job.

## Desktop agent -> mini-PC

For an agent running on the desktop, use SSH stdio to launch the same Compose job on the mini-PC. The remote project root is mandatory because the desktop checkout path is not necessarily the mini-PC path:

~~~bash
./bin/mcp-lab agent config --ssh-target core@192.168.2.100 --remote-root /path/to/project
~~~

The generated SSH command uses ssh -T, BatchMode=yes and StrictHostKeyChecking=yes. It requires working SSH key authentication and a pre-approved host key in known_hosts. The remote command invokes the project-local launcher; no remote Python installation is required.

## Supported boundary

Any MCP-compatible agent that supports stdio can connect. Client configuration formats differ; the generated mcpServers JSON shape is transport-neutral and can be adapted to a client-specific wrapper.

Streamable HTTP remains deferred. Add it only if a concrete local client cannot use stdio or SSH stdio, and only on loopback with an explicitly tested authentication boundary.

## Security

- Agent containers run as the invoking non-root UID/GID.
- The OpenAI Runtime API Key is not mounted or passed to local agents.
- No Docker socket, host network, privileged mode or public port is required.
- The agent receives only the tools exposed by the selected MCP server.
- Mutating and privileged tools remain governed by their existing server-side validation and confirmation requirements.
