# Verification — universal install and deployment lifecycle

Date: 2026-12-12. Host: Linux x86_64, Docker Engine 29.10.1, no passwordless
sudo (fallback path exercised).

## Clean-clone installation

`git clone` of `main` at `b3c1ced9` into a fresh directory, `.env` pre-seeded
with a scratch state root and a dedicated image tag, then `./mcp-lab install`:

- exit code 0; result JSON `status: installed`, `state_gid: 1000` (no-root
  fallback), all four developer components reported by the in-container
  smoke test.
- Broker healthy, Core `core_status: ready`, `state_status: ready`.

## Lifecycle

- `./mcp-lab status` → core ready, state ready.
- `./mcp-lab doctor` → exit 0.
- `./mcp-lab logs --service broker` → broker log line.
- `./mcp-lab stop` → both services exited; `start` and `restart` → exit 0.
- `./mcp-lab uninstall` → containers removed, state root survives.
- `./mcp-lab uninstall --purge` → refuses without `--confirm`.
- `./mcp-lab uninstall --purge --confirm` → clear actionable error when the
  state root contains container-owned parts and sudo is unavailable.

## Tests

Full suite: 771 passed, 2 skipped, 0 failed (385 s). The 12 prior environment
errors are gone (hermetic state). The 2 skips are pre-existing platform
limitations: `test_integration_beads` (pinned `bd` not on PATH) and
`test_infrastructure_linux` (systemctl behind non-interactive sudo).

`tests/test_deploy.py`: 13 passed.

## Compose

`docker compose config --quiet` passes for the generic layout and for
`compose.yaml:deploy/compose.minipc.yaml`; the override keeps project name
`mcp-lab-live` and its own Broker command/volumes/identity.