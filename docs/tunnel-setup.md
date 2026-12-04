# OpenAI Tunnel setup and backend replacement

## Responsibility split

The OpenAI tunnel client is a local edge process. It authenticates to the OpenAI control plane, receives MCP requests for one tunnel and forwards them to the configured local MCP binding.

Three values have different roles:

| Value | Where it belongs | Purpose |
|---|---|---|
| Tunnel ID | Local tunnel-client profile and ChatGPT connector selection | Identifies the tunnel |
| Runtime API Key | Local secret store, referenced by the tunnel-client profile | Authenticates polling and response delivery |
| Admin API Key | Optional operator-only secret | Tunnel CRUD; not needed by the long-running runtime |

The runtime key is not a ChatGPT connector secret and must never be pasted into a tool description, agent prompt or repository file. The runtime principal needs Tunnels Read and Use for the selected tunnel. Admin permissions are separate.

## Target one-time onboarding

The planned MCP Lab setup wizard will ask for:

1. the existing Tunnel ID;
2. the Runtime API Key, entered through a hidden prompt or supplied through an existing secret reference.

It will then:

- validate the tunnel ID format;
- write the runtime key to a user-owned secret file with mode 0600, or retain a supplied env: / file: reference;
- generate a native tunnel-client profile with the secret reference, never the literal key;
- bind channel main to the stable MCP Lab gateway;
- run tunnel-client doctor and a read-only MCP handshake;
- print the ChatGPT connector settings location and the tunnel ID.

The wizard is planned, not yet shipped. A strict structural config loader exists and validates the Tunnel ID and the shape of the `env:` / `file:` secret reference, but it does not resolve the key, create a secret file, render a native profile or run tunnel-client doctor. The stdio gateway command exists, but it is not yet qualified against the real tunnel client. The current repository does not authorize changing an active tunnel profile.

## What is implemented today

- `mcp-lab config validate` loads the versioned config, validates its structure and freezes the backend registry.
- `mcp-lab gateway stdio` starts the tunnel-facing stdio server with the configured `openai-tunnel` principal.
- `mcp-lab agent serve` starts the same stdio gateway for local agents, pinned to the shared least-privileged `local-agent` principal.
- `mcp-lab agent config` emits a generic stdio MCP client configuration.

These commands are test-covered against a deterministic fake backend. They do not prove a working connection to the live OpenAI tunnel or the current production MCP runtime.

## Native profile shape

The tunnel-client v0.0.20 configuration supports a runtime-key reference and a named main-channel binding. A stdio binding has this shape:

~~~yaml
config_version: 1
control_plane:
  tunnel_id: tunnel_0123456789abcdef0123456789abcdef
  api_key: file:/run/secrets/mcp-lab-runtime-api-key
mcp:
  commands:
    - channel: main
      command: /usr/local/bin/mcp-lab gateway stdio
~~~

For a Streamable HTTP gateway, the main binding uses mcp.server_urls with channel main and the local MCP URL instead of mcp.commands.

This is a target profile example, not an instruction to install or activate an unfinished gateway. Keep the existing working tunnel profile untouched until the gateway passes its acceptance gates.

## Replacing the MCP implementation

After the gateway is qualified, backend replacement is intentionally independent from the OpenAI connection:

1. register the new implementation under the existing logical backend ID;
2. validate its transport, tool catalogue and compatibility with the public contracts;
3. run read-only contract tests against the candidate backend;
4. create and validate a new immutable registry snapshot;
5. promote the snapshot through the gateway's controlled reload;
6. verify the same public tool names and schemas through ChatGPT and local agents.

The Tunnel ID, Runtime API Key reference, ChatGPT connector and public tool contracts remain unchanged. The gateway switches the backend behind the stable route table.

## ChatGPT connector

Once the local tunnel runtime is healthy, configure ChatGPT using the Tunnel connection and select or paste the existing Tunnel ID in connector settings. The Runtime API Key remains local to tunnel-client.

Useful official references:

- [Tunnel client configuration](https://github.com/openai/tunnel-client/blob/v0.0.20/docs/configuration.md)
- [Connector request flow](https://github.com/openai/tunnel-client/blob/master/docs/connectors.md)
- [ChatGPT connector settings](https://chatgpt.com/#settings/Connectors)

## Operational constraints

- Do not create a new tunnel or key when an existing approved pair is intended.
- Do not place an Admin API Key in the long-running runtime profile.
- Do not commit profile files containing literal secrets.
- Do not change the active tunnel, current MCP server, network rules or systemd units during repository-only development.
- Every cutover requires a backup, exact profile/runtime hashes, doctor, MCP contract parity, health checks and a tested rollback.
