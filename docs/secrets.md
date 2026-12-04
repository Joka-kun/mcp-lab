# Project-local secrets

MCP Lab separates the OpenAI tunnel credential from credentials required by the canonical MCP server. All secret material stays under the selected checkout's `.secrets/` directory, which is excluded from Git and Docker build context.

## Layout

| Path | Purpose | Container access |
|---|---|---|
| `.secrets/runtime-api-key` | OpenAI Runtime API Key used by official tunnel-client | CLI: read/write; tunnel: read-only; agent: not mounted; migrator: not mounted |
| `.secrets/server.env` | Environment variables required by the canonical MCP server | Injected by Compose into CLI, tunnel and agent; not mounted as a file |
| `.secrets/server/` | File-based credentials required by the canonical MCP server | Tunnel: read-only at `/run/secrets/server`; agent: read-only at the same path; CLI: available under `/run/secrets/server`; migrator: not mounted |

The host launcher creates an empty `server.env` file with mode 0600 and a `server/` directory with mode 0700. It never writes secret values into them.

## Server environment

Add one variable per line to `.secrets/server.env`:

~~~dotenv
# Example only — add variables required by the selected MCP server.
# SERVICE_ENDPOINT=https://service.example
# SERVICE_TOKEN=replace-with-a-local-secret
~~~

Compose injects these values into the CLI, tunnel and agent containers. The file itself is not copied into the image or mounted into containers. Do not put the OpenAI Runtime API Key in this file; use `.secrets/runtime-api-key`.

## File-based server credentials

Place file-based server credentials under `.secrets/server/`. The canonical server can refer to them at `/run/secrets/server/<filename>` in both the tunnel and local-agent containers. Files should be owned by the project user and have restrictive permissions; the parent directory is mode 0700 and mounts are read-only.

## Isolation rules

- The CLI service is the only service with read/write access to the full `.secrets/` directory.
- The tunnel service receives the OpenAI Runtime API Key and server credentials, all read-only.
- The local-agent service receives only server-specific environment/file secrets. It never receives the OpenAI Runtime API Key.
- The migrator receives no secrets at all.
- No secret is baked into the Docker image, committed to Git, printed by `config show` or passed as a literal command-line argument.
- `.secrets/` is excluded by both `.gitignore` and `.dockerignore`.

For tunnel key rotation, rerun `./bin/mcp-lab setup --force --replace-key` after confirming the new key; the CLI writes the new file atomically. For server credential rotation, edit the project-local server env/file secret; new agent invocations pick up the change, while the tunnel service should be restarted with `./bin/mcp-lab tunnel restart`.
