# OpenAI tunnel-client setup

The official tunnel-client owns tunnel authentication, polling, response delivery and MCP transport binding. MCP Lab stores the Tunnel ID, a Runtime API Key file reference and the canonical MCP server command. It does not implement the tunnel protocol.

The tunnel-client and MCP server run inside the project-scoped Docker Compose service. The host does not need a tunnel-client binary or Python runtime.

## Current status

The Docker tunnel service, health check, secret mount and scoped lifecycle commands are implemented. The canonical runtime has not yet been imported or accepted. Do not run `setup`, `tunnel doctor` or `tunnel start` until the two-phase runtime migration and 41/42-tool acceptance gates pass.

Safe preparation commands:

~~~sh
./bin/mcp-lab install
./bin/mcp-lab status
~~~

## Setup after runtime acceptance

~~~sh
./bin/mcp-lab setup --tunnel-id tunnel_...
./bin/mcp-lab tunnel doctor
./bin/mcp-lab tunnel start
./bin/mcp-lab tunnel status
./bin/mcp-lab tunnel logs
~~~

The setup command prompts for the OpenAI Runtime API Key without echoing it. It writes the key to `.secrets/runtime-api-key` with mode 0600 and stores only the file reference in `.state/config.json`. The `.secrets` directory is mode 0700. The CLI service can write the secret; the long-running tunnel service mounts `.secrets` read-only. Server-specific environment variables live separately in `.secrets/server.env`; file-based server credentials live in `.secrets/server/`. Both are project-local and excluded from Git.

The default canonical server command is the container's Python executable plus `/workspace/runtime/server.py`. There is no host `.venv`, host `~/.config` path or user systemd unit.

## Lifecycle and duplicate protection

- `./bin/mcp-lab tunnel start` starts only this checkout's Compose tunnel service.
- `./bin/mcp-lab tunnel stop` stops only this checkout's tunnel service.
- `./bin/mcp-lab tunnel restart` recreates only this checkout's tunnel service after duplicate checks.
- `./bin/mcp-lab tunnel status` and `logs` are scoped to this Compose project.
- `./bin/mcp-lab tunnel doctor` runs the official tunnel-client doctor inside the CLI container.

Before start/restart, the host launcher checks Compose Tunnel ID labels and visible host processes. If an external container or legacy host process has the same or an unknown Tunnel ID, startup is refused. It never stops or kills another project. The internal health listener binds only to container loopback; no MCP or health port is published.

The local agent receives only the server-specific env/file secrets and never receives `.secrets/runtime-api-key`. See [the secrets model](secrets.md).

The initial container baseline remains official tunnel-client v0.0.20. Version 0.0.22 is a candidate and is not promoted without isolated qualification. Existing tunnel profiles and the current production tunnel remain untouched.

Upstream references:
- https://github.com/openai/tunnel-client/blob/master/docs/configuration.md
- https://github.com/openai/tunnel-client/blob/master/docs/end-user-guide.md
- https://github.com/openai/tunnel-client/blob/master/docs/deployment/docker.md
- https://github.com/openai/tunnel-client/blob/master/docs/connectors.md

The tunnel's stdout/stderr are retained by Docker's `local` logging driver with a 10m per-file / 3-file rotation policy. There is no Python tee or automatic duplicate `tunnel.log`. To retain a snapshot inside the project directory, run `docker compose` through the scoped lifecycle command or export the stream with `./bin/mcp-lab tunnel logs > .state/logs/tunnel-export.log` and stop following with Ctrl+C. Old project log files are not deleted automatically. Arbitrary native run-flag overrides are not part of the CLI; the binding and loopback health address come from validated configuration.

Start, run and restart share one lifecycle guard; all tunnel subcommands reject extra arguments. Failed Docker container inventory or own-container process inspection aborts startup rather than being treated as an empty result. The host process scan remains best-effort, and is not an atomic distributed ownership lock.
