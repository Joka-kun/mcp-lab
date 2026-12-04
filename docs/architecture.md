# Architecture

## Decision

MCP Lab is a modular monolith with one canonical MCP server, one operator CLI and the official OpenAI tunnel-client.

The MCP server owns tools, schemas and application logic. The official tunnel-client owns tunnel authentication, polling, response delivery and the ChatGPT transport binding. Local agents connect directly to the same MCP server over standard MCP stdio.

## Runtime topology

~~~text
ChatGPT connector
       |
OpenAI Secure MCP Tunnel
       |
official tunnel-client
       | main / stdio
       v
one canonical MCP server
       |
registered tool modules
       ^
       |
local MCP agents (stdio or SSH stdio)

mcp-lab CLI -> local config, server binding, diagnostics and lifecycle
~~~

No custom gateway, agent-runtime process, database, Redis, message broker or UI is required.

## Component boundaries

| Component | Owns | Does not own |
|---|---|---|
| MCP server | Tool catalogue, schemas, application logic and MCP protocol | Tunnel polling or OpenAI authentication |
| tunnel-client | Tunnel ID, Runtime API Key, polling, response delivery and channel binding | Tool definitions or business logic |
| mcp-lab CLI | Setup, local config, doctor, server selection, agent snippets and service lifecycle | A second MCP protocol implementation |
| Local agents | MCP client sessions and their own workflows | Server-side tool implementations |
| systemd | Process supervision and restart policy | Application routing or tool policy |

## Replaceable server binding

Local configuration contains only:
- Tunnel ID;
- Runtime API Key reference (file: or env:);
- MCP server command as an argv array.

The CLI converts that configuration into official tunnel-client flags. Replacing the server updates only server.command. Tunnel ID, Runtime API Key reference and the ChatGPT connector remain unchanged.

A replacement server is not automatically compatible merely because it speaks MCP. `mcp-lab server set` launches the candidate and requires initialize, tools/list and input-schema checks before saving the new binding. This protocol check calls no tools. Business-specific read-only smoke calls remain a separate, explicitly selected acceptance step; the CLI never guesses which tools are safe to invoke.

The migration verifier can emit the full catalogue. After successful 41/42-tool acceptance, the migration stores exact tool descriptions and input schemas in `runtime/TOOL-CATALOGUE.json` and scans that file with Gitleaks before publishing it.

## Local-agent interoperability

Stdio is the default transport because it requires no listening port and is supported by MCP-compatible local clients that can launch a process. Generated local entries launch the stable `bin/mcp-lab server run` wrapper, which forwards stdio and fixes the working directory; changing `server.command` does not invalidate saved agent configuration. For an agent on another LAN host, use SSH stdio to launch the same wrapper on the mini-PC.

A shared HTTP endpoint is deferred. The imported legacy runtime may contain an HTTP transport, but MCP Lab does not expose or start it by default. Add loopback Streamable HTTP only when a concrete client cannot use stdio/SSH and after its authentication boundary is qualified. Do not revive the custom gateway for convenience.

The OpenAI tunnel is not required for local agents. They do not receive the Runtime API Key.

## Runtime and dependency boundary

- Existing production MCP SDK remains pinned to v1.30.0.
- MCP SDK v2.3.0 remains an isolated candidate until the actual 41/42-tool runtime passes parity.
- Use the exact runtime dependency lock imported with the source snapshot.
- Do not upgrade tunnel-client automatically. Installed v0.0.20 remains the active baseline; v0.0.22 remains a candidate pending isolated qualification.
- The hosted tunnel request deadline is 120 seconds. Tool timeouts must leave room for transport and queue overhead.

## Security

- Store the Runtime API Key in a mode-0600 file for the supervised systemd service. An env: reference is supported for foreground doctor/run commands; systemd installation rejects it unless a separately managed user-manager environment is deliberately configured.
- Store only a file: or env: reference in config.
- Never put a literal key in Git, logs, prompts, MCP tool descriptions or command-line arguments.
- Do not use an Admin API Key for the long-running tunnel daemon.
- Keep existing tunnel profiles untouched.
- Never run two tunnel-client processes for the same Tunnel ID.
- A shared bearer token is not per-agent identity. The default local stdio process runs under the invoking OS user.

## Conditional HTTP/facade exception

A thin SDK-based facade or HTTP adapter is allowed only after a concrete requirement and acceptance test demonstrate it is needed. If introduced, use official MCP SDK Client/Server APIs, keep it in-process first, and avoid a second tool registry.

## Deferred

Distributed agent orchestration, memory services, multi-tenant administration, REST/gRPC federation, A2A, database/Redis, a web UI and per-agent identity are not MVP requirements.
