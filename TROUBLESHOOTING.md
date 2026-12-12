# MCP Lab — Troubleshooting

Start with `./mcp-lab doctor` (explained host, state, Docker and service
findings) and `./mcp-lab logs`. `./mcp-lab status` reports the layered
host/container/component picture; every doctor finding states what was checked,
where it ran, why it warns, whether it is a real problem and what to do.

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

## Status reports `partial`, or components look missing

Developer components (Beads, OpenSpec, Codebase Memory, Superpowers) are
installed **inside the Core container**, not on the host. `./mcp-lab status`
therefore reads the inventory from the live container and labels its source; a
missing host binary is not a fault. If Core is unreachable, status reports the
container side as `unknown` instead of guessing. Superpowers is agent-side and
counts through its qualification alone — it never needs a host binary.

## State directory permission errors

`MCP Lab state path must be owner-only` — the state directory is not 0700. On a
Docker deployment the state root is intentionally owned by the container
identity (65532:65532); backup, restore, list, verify and status delegate to
the container, so you do not chown/chmod it by hand. For a host-owned state
directory, `chmod 700` it, or point `MCP_LAB_STATE_DIR`/`MCP_LAB_STATE_ROOT`
elsewhere.

## Backup or restore fails

- `state is busy with maintenance` — an active write operation holds the
  barrier; re-run once it completes.
- `not enough disk space` — free space under `<state-root>` and re-run.
- `backup not found` — check `./mcp-lab backup list` for the ID.
- A restore that fails partway moves the saved state back, so the original data
  stays available; the previous state is under `<state-root>/pre-restore-*`.

## Update failed

`compose-update.sh` retains the baseline image (`mcp-lab:rollback`) and a
state snapshot; see UPGRADE.md for manual rollback.

## Still stuck

`./mcp-lab doctor` plus `./mcp-lab logs --tail 400` is the first diagnostic
bundle. File an issue with both outputs and `./mcp-lab status`.