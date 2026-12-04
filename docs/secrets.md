# Project-local secrets

MCP Lab separates the OpenAI tunnel credential from credentials required by the canonical MCP server. All secret material stays under the selected checkout's `.secrets/` directory, which is excluded from Git and Docker build context.

## Layout

| Path | Purpose | Container access |
|---|---|---|
| `.secrets/runtime-api-key` | OpenAI Runtime API Key used by official tunnel-client | CLI: read/write; tunnel: read-only; agent: not mounted; migrator: not mounted |
| `.secrets/server.env` | Environment variables required by the canonical MCP server | Injected by Compose into CLI, tunnel and agent; CLI/tunnel can also see it through their full secret-directory mount |
| `.secrets/server/` | File-based credentials required by the canonical MCP server | Tunnel: read-only at `/run/secrets/server`; agent: read-only at the same path; CLI: available under `/run/secrets/server`; migrator: not mounted |

The host launcher creates an empty `server.env` file with mode 0600 and a `server/` directory with mode 0700. It never writes secret values into them.

## Server environment

Add one variable per line to `.secrets/server.env`:

~~~dotenv
# Example only — add variables required by the selected MCP server.
# SERVICE_ENDPOINT=https://service.example
# SERVICE_TOKEN=replace-with-a-local-secret
~~~

Compose injects these values into the CLI, tunnel and agent containers. The file is not copied into the image; CLI/tunnel also see it through their explicit full secret-directory mount, while the agent does not. Do not put the OpenAI Runtime API Key in this file; use `.secrets/runtime-api-key`.

When `tunnel.api_key_ref` is an `env:NAME` reference, the local-agent launcher and read-only verifier remove exactly `NAME` from the MCP child environment. This includes `OPENAI_API_KEY` when it is selected as the tunnel key (the official tunnel-client accepts it as a fallback when `CONTROL_PLANE_API_KEY` is unset). `OPENAI_API_KEY` is not globally stripped: if it is not the selected tunnel key, it may remain available as a server/provider credential. `CONTROL_PLANE_API_KEY` and `MCP_LAB_TUNNEL_CLIENT` are reserved tunnel-only variables and are always removed from local MCP children. See the [tunnel-client v0.0.20 configuration reference](https://github.com/openai/tunnel-client/blob/v0.0.20/docs/configuration.md).

## File-based server credentials

Place file-based server credentials under `.secrets/server/`. The canonical server can refer to them at `/run/secrets/server/<filename>` in both the tunnel and local-agent containers. Files should be owned by the project user and have restrictive permissions; the launcher creates `.secrets/server/` at mode 0700 and mounts are read-only. The private writer opens every path component descriptor-relative with `O_DIRECTORY|O_NOFOLLOW`, rejects symlinked ancestors and unsafe group/world-writable directories (except sticky shared directories such as `/tmp`), creates missing directories at mode 0700, and never chmods existing parent directories. Secret files are staged at mode 0600 and atomically published.

File references are validated read-only before launch. The validator opens every parent component descriptor-relative with `O_DIRECTORY|O_NOFOLLOW` and `create=False`, rejects symlinked ancestors and unsafe group/world-writable directories, then opens the final file with `O_NOFOLLOW|O_NONBLOCK` and checks the opened descriptor with `fstat`. The file must be regular, owned by the current effective user, owner-readable, no more permissive than 0600 and at least 16 bytes. Missing parent paths are rejected without creating directories; this differs from the private writer, which may create missing 0700 directories.

## Isolation rules

- The CLI service is the only service with read/write access to the full `.secrets/` directory.
- The tunnel service receives the OpenAI Runtime API Key and server credentials, all read-only.
- The local-agent service receives only server-specific environment/file secrets. It never receives the OpenAI Runtime API Key.
- The migrator receives no configured MCP Lab secret mounts.
- No service mounts the checkout root: a read-only root bind would still expose `.secrets/` to the agent running under the owner UID. Code is sourced from the built image. The shared writable `.state` is not a security boundary against a malicious runtime, and no secret values should be written there. The tunnel and its stdio child share a container; stronger isolation is a separate design gate.
- No secret is baked into the Docker image, committed to Git, printed by `config show` or passed as a literal command-line argument.
- `.secrets/` is excluded by both `.gitignore` and `.dockerignore`.

For tunnel key rotation, rerun `./bin/mcp-lab setup --force --replace-key` after confirming the new key; the CLI writes the new file atomically. For server credential rotation, edit the project-local server env/file secret; new agent invocations pick up the change, while the tunnel service should be restarted with `./bin/mcp-lab tunnel restart`.

Configuration and key writes share one private atomic file writer. It pins the parent directory through file descriptors, does not follow symlinks, preserves existing directory modes, and fsyncs the published file and parent. Initial key creation cannot overwrite a concurrently created file; explicit rotation remains required for replacement. Setup validates the selected server executable before prompting for or changing a key. Config and key are individually atomic, not a two-file transaction: a later disk/config write failure after key rotation still requires operator recovery. Do not edit the project directory concurrently during setup.
