# OpenAI Tunnel setup and MCP server replacement

## Responsibility split

The official OpenAI tunnel-client owns tunnel authentication, polling, response delivery, channel routing and the local MCP transport binding. MCP Lab must not reimplement the tunnel protocol.

The normal ChatGPT setup uses only:

1. Tunnel ID — identifies the tunnel and is selected in the ChatGPT connector.
2. Runtime API Key — authenticates the local tunnel-client while polling and posting responses.

The Runtime API Key remains a local env/file secret reference. No Organization ID, Admin API Key or manually assembled HTTP headers are required for the normal stdio tunnel path.

## Use the official CLI as the source of truth

For a new isolated profile, follow the current official CLI workflow:

~~~bash
tunnel-client help quickstart
tunnel-client profiles samples list
tunnel-client init --sample sample_mcp_stdio_local \
  --profile mcp-lab-candidate \
  --tunnel-id <TUNNEL_ID> \
  --mcp-command "<PATH_TO_MCP_SERVER>"
tunnel-client doctor --profile mcp-lab-candidate --explain
tunnel-client run --profile mcp-lab-candidate
~~~

Provide CONTROL_PLANE_API_KEY through the local environment or an approved secret reference. Never paste the key into ChatGPT, a prompt, Git, an issue, a log or a tool description.

Use init only to create an isolated candidate profile. Do not overwrite an active profile as part of repository development.

## Existing account/profile safety

- Preserve the current-account profile homelab2.
- Leave the older homelab profile untouched.
- Do not start a second stdio tunnel-client instance for the same Tunnel ID.
- Do not overlap tunnel-client instances during a restart or server replacement.
- Do not change ports, firewall rules, systemd services or router settings during repository-only development.

## Replacing the MCP server

The tunnel-client main binding targets either an MCP command (stdio) or an MCP server URL (Streamable HTTP). To replace the server while retaining the ChatGPT connector:

1. prepare and test the new MCP server independently;
2. verify its tool catalogue and read-only calls with an independent MCP client;
3. stop the one active tunnel-client instance for the selected Tunnel ID;
4. change only the local MCP command or URL in the approved profile;
5. run tunnel-client doctor and verify readiness;
6. start the single tunnel-client instance;
7. verify ChatGPT discovery and a read-only tool call;
8. roll back to the recorded previous command/URL if any check fails.

The Tunnel ID, Runtime API Key reference and ChatGPT connector remain unchanged. The exposed tool catalogue may change with the replacement server. A stable facade is an optional future feature, not a default requirement.

## Transport and channel constraints

- The main channel is required.
- Additional channels can be configured, but they are not automatically one combined tool catalogue. Verify product routing before relying on them for aggregation.
- Stdio supports one active tunnel-client instance per Tunnel ID.
- The hosted tunnel request deadline is 120 seconds. Set tool deadlines below that limit with room for queue and transport overhead.
- The hosted serialized request/response limit is 10 MiB. Keep tool outputs bounded and do not assume the full envelope is available to tool content.
- Use Streamable HTTP only when the server is reachable from the tunnel-client host and its authentication path is explicitly tested. The existing shared HTTP endpoint requires a bearer token; do not silently add manual headers to the ChatGPT stdio path.

## Current implementation status

MCP Lab does not yet automate this workflow. The current prototype parses tunnel metadata but does not resolve the runtime key, generate a native tunnel-client profile or run doctor. The next implementation should be a thin wrapper around the official CLI, not a second tunnel manager.

Official references:

- [Tunnel client connector flow and limits](https://github.com/openai/tunnel-client/blob/master/docs/connectors.md)
- [Tunnel client v0.0.22 release](https://github.com/openai/tunnel-client/releases/tag/v0.0.22)
- [ChatGPT connector settings](https://chatgpt.com/#settings/Connectors)
