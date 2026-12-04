# Local MCP agents

A local agent is an MCP client. It launches the same canonical MCP server used by the official OpenAI tunnel-client. MCP Lab does not create an agent-specific server, gateway or duplicate tool registry.

## Current Core status

The current product Core uses MCP Python SDK 2.3.0 and exposes exactly two read-only tools: `health` and `capabilities`. CI has verified real STDIO initialize/tools/list discovery against the built image and a separate compatibility session using MCP SDK 1.30.0.

This is a qualified Core slice, not full product acceptance. A clean-host install, live local-agent handshake on a clean host, ChatGPT tunnel end-to-end test and complete Developer/Infrastructure workflows remain release gates.

## Local agent configuration

Build the project-scoped Core image and generate a standard client configuration:

```sh
./bin/mcp-lab install
./bin/mcp-lab agent config
```

The generated MCP client entry uses the absolute project launcher path `bin/mcp-lab` with arguments `server run`. The launcher derives the same project identity, UID/GID and image tag used by installation. It checks that the image exists and invokes Compose without building during the STDIO session.

To run the server directly for a manual STDIO check:

```sh
./bin/mcp-lab server run
```

The agent service runs as the project owner with a read-only container root, dropped capabilities and no Docker socket, host networking or published port. It mounts project-local `.state` and only the server-specific credential directory. It receives variables from `.secrets/server.env` and a read-only mount of `.secrets/server/`; it never receives the OpenAI Runtime API Key at `.secrets/runtime-api-key`.

The checkout is not mounted into the current agent service. Server code comes from the built image. After changing Core code, rebuild with `./bin/mcp-lab install` before starting an agent. The configured server command is read from `.state/config.json`; only a genuinely absent config permits the canonical default.

## Verification

Run the read-only protocol verifier:

```sh
./bin/mcp-lab verify
```

It performs MCP initialize and tools/list discovery without invoking any tool. An optional `--expected-count N` accepts an exact count from 0 to 4096. Do not hard-code a legacy tool count: the current Core contract is defined by MCP Lab's own OpenSpec requirements and tests.

Discovery does not prove that a tool's underlying operation is functionally ready. A successful CI STDIO handshake also does not replace a clean-host acceptance test.

## Selecting an alternative server

```sh
./bin/mcp-lab server set --command 'python /absolute/path/to/server.py'
```

The CLI verifies the candidate using initialize/tools/list before updating the project-local binding. On failure, the existing binding remains unchanged and the tunnel is not restarted automatically.

Only select trusted code. Verification starts the candidate process; it is not a sandbox. The candidate runs in the agent service with its configured server-specific environment and read-only credential mount. Do not use this command to launch untrusted third-party code.

## Remote agent over SSH STDIO

For an agent running on another machine, generate an SSH-based client configuration:

```sh
./bin/mcp-lab agent config --ssh-target operator@server.example --remote-root /srv/mcp-lab
```

The remote MCP Lab checkout must already be installed at that exact absolute path. The generated command uses SSH STDIO with BatchMode and strict host-key checking. It does not publish an MCP port and does not provide the remote agent with the OpenAI Runtime API Key.

The generator only constructs the remote command. A live remote handshake remains a separate acceptance test.

See [the secrets model](secrets.md) for the separation between server credentials and the OpenAI tunnel key.
