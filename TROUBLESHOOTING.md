# MCP Lab — Troubleshooting

Start with `./mcp-lab doctor` (host, state and Docker indicators) and
`./mcp-lab logs`.

## Install fails

| Symptom | Cause | Fix |
|---|---|---|
| `Docker Engine is not installed` | no docker on PATH | Install Docker Engine + Compose plugin. |
| `Docker daemon is not reachable` | daemon down | `sudo systemctl start docker` / start Docker Desktop. |
| `Docker Compose plugin is missing` | no compose plugin | Install `docker-compose-plugin`. |
| `Cannot create /var/lib/mcp-lab/.state` | no write permission, no sudo | Run install with sudo, or set `MCP_LAB_STATE_ROOT` in `.env` to a writable path. |
| Build fails downloading components | no network | Build on a connected host and transfer the image (see INSTALL.md, offline). |
| Build fails checksum | corrupted/changed archive | Re-run; the pinned digest in `versions/components.lock.json` is authoritative. |

## Broker never becomes healthy

- `./mcp-lab logs --service broker` — look for socket or permission errors.
- `MCP_LAB_DOCKER_GID` wrong → Broker cannot connect to the Docker socket.
  Re-run `./mcp-lab install` (it re-detects the socket GID).
- State root not group-traversable → `broker execution_root must be …
  group-traversable`. Re-run install; it re-applies mode 2710/2770.

## Core not ready

- `./mcp-lab logs --service mcp`.
- `MCP_LAB_STATE_DIR` mismatch between Core and Broker → both must derive it
  from the same `MCP_LAB_STATE_ROOT`.

## `dev_claim` fails closed

No worker test profiles configured. Set `MCP_LAB_TEST_PROFILES_JSON` and
`MCP_LAB_DEFAULT_TEST_PROFILE` in `.env` (see CONFIGURATION.md), then
`./mcp-lab restart`.

## Worker fails with `Cannot connect to the Docker daemon`

The Broker's Docker endpoint or socket mount is wrong. Check
`MCP_LAB_DOCKER_SOCKET` / `MCP_LAB_DOCKER_ENDPOINT` in `.env`.

## Git refuses the workspace as dubious

The deployment declares scoped `safe.directory` via `GIT_CONFIG_*`; on custom
overrides add the repository path to that allowlist (see
deploy/compose.minipc.yaml for the pattern).

## State directory permission errors

`MCP Lab state path must be owner-only` — the state directory is not 0700.
`chmod 700` it, or point `MCP_LAB_STATE_DIR`/`MCP_LAB_STATE_ROOT` elsewhere.

## Update failed

`compose-update.sh` retains the baseline image (`mcp-lab:rollback`) and a
state snapshot; see UPGRADE.md for manual rollback.

## Still stuck

`./mcp-lab doctor` plus `./mcp-lab logs --tail 400` is the first diagnostic
bundle. File an issue with both outputs and `./mcp-lab status`.