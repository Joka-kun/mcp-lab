# OpenAI tunnel-client setup

The official tunnel-client owns tunnel authentication, polling, response delivery and MCP transport binding. MCP Lab stores the Tunnel ID, a Runtime API Key file reference and the canonical MCP server command. It does not reimplement the tunnel protocol.

The tunnel-client and MCP server run inside this checkout's project-scoped Docker Compose service. The host does not need a tunnel-client binary or Python runtime.

## Current status

The current Core image contains the official OpenAI tunnel-client v0.0.20, pinned by architecture-specific SHA-256. The CLI setup flow, isolated secret mounts, tunnel health check, duplicate-owner guard and project-scoped lifecycle commands are implemented.

This is not yet a full production acceptance claim: clean-host installation, a live ChatGPT tunnel handshake, full Developer/Infrastructure workflows and production cutover remain separate release gates. Do not modify or stop an existing tunnel or service as part of testing MCP Lab.

## Configure a new MCP Lab installation

```sh
./bin/mcp-lab install
./bin/mcp-lab setup --tunnel-id tunnel_...
./bin/mcp-lab tunnel doctor
./bin/mcp-lab tunnel start
./bin/mcp-lab tunnel status
./bin/mcp-lab tunnel logs
```

The setup command prompts for the OpenAI Runtime API Key without echoing it. It writes the key to `.secrets/runtime-api-key` with mode 0600 and stores only the file reference in `.state/config.json`. The `.secrets` directory is mode 0700.

MCP Lab does not import a tunnel profile, Tunnel ID, API key, host path or service configuration from the previously installed system. The operator supplies the values for this installation explicitly.

Server-specific environment variables live separately in `.secrets/server.env`; file-based server credentials live in `.secrets/server/`. Both are project-local and excluded from Git. The local agent receives only server-specific env/file credentials and never receives `.secrets/runtime-api-key`.

The default canonical server command is the container's Python executable plus `/workspace/runtime/server.py`. There is no host `.venv`, host `~/.config` path or user systemd unit.

## Lifecycle and duplicate protection

- `./bin/mcp-lab tunnel start` starts only this checkout's Compose tunnel service.
- `./bin/mcp-lab tunnel stop` stops only this checkout's tunnel service.
- `./bin/mcp-lab tunnel restart` recreates only this checkout's tunnel service after duplicate checks.
- `./bin/mcp-lab tunnel status` and `logs` are scoped to this Compose project.
- `./bin/mcp-lab tunnel doctor` runs the official tunnel-client doctor inside the CLI container.

Before start/restart, the host launcher checks Compose Tunnel ID labels and visible host processes. If an external container or a host process with the same or unknown Tunnel ID may already own the tunnel, startup is refused. It never stops or kills another project. The internal health listener binds only to container loopback; no MCP or health port is published.

The tunnel's stdout/stderr are retained by Docker's `local` logging driver with a 10m per-file / 3-file rotation policy. There is no Python tee or automatic duplicate `tunnel.log`. To retain a snapshot inside the project directory, export the stream with `./bin/mcp-lab tunnel logs > .state/logs/tunnel-export.log` and stop following with Ctrl+C. Old project log files are not deleted automatically.

Arbitrary native run-flag overrides are not part of the CLI; the binding and loopback health address come from validated configuration. Start, run and restart share one lifecycle guard; all tunnel subcommands reject extra arguments. Failed Docker container inventory or own-container process inspection aborts startup rather than being treated as an empty result. The host process scan remains best-effort, and is not an atomic distributed ownership lock.

## Version policy

The current image pins official tunnel-client v0.0.20. Version 0.0.22 is a candidate and must not be promoted without isolated installation, doctor, STDIO, health and rollback qualification. Release availability alone is not qualification.

Upstream references:
- https://github.com/openai/tunnel-client/blob/v0.0.20/docs/configuration.md
- https://github.com/openai/tunnel-client/blob/v0.0.20/docs/end-user-guide.md
- https://github.com/openai/tunnel-client/blob/v0.0.20/docs/deployment/docker.md
- https://github.com/openai/tunnel-client/blob/v0.0.20/docs/connectors.md
