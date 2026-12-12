# Design — backup/restore one-command UX and honest host diagnostics

## Root cause

`deploy.ensure_state_root` gives the state root to the container identity
(`chown 65532:65532`, `chmod 2710`) so the rootless Core/Broker can write it.
The host CLI runs as the invoking user. `state.private_state_dir` →
`_assert_owned_private` requires `st_uid == getuid()` and mode 0700/0600, so a
container-owned state root fails every host-side state operation. In addition,
`default_state_dir` never reads the deployment `.env`, so the host CLI does not
even resolve `MCP_LAB_STATE_ROOT` unless the operator exports
`MCP_LAB_STATE_DIR`. The manual procedure (stop, chown, chmod, repoint env,
run, chown back) is the workaround for these two facts.

## Decision: delegate state operations to the container

The host CLI stays the user interface. When the state root is owned by the
container identity and Docker is available, the CLI runs the same
`mcp-lab backup …` / `mcp-lab restore …` command inside the existing Core
image — via `docker compose exec` when the service is running, otherwise
`docker compose run --rm` as a short-lived isolated maintenance process. The
operation therefore runs as the correct owner (65532) with the same
bind-mounted state root, at the identical absolute path.

Why this is minimal:

- No new service, no new abstraction layer, no universal state manager.
- No extra privileges for Core/Broker; the Docker socket is not given to any
  new component (the host CLI already drives `docker compose`).
- Ownership and permission checks are unchanged; they simply pass because the
  operation runs as the owner.
- The state root's owner is not changed for backup.
- Host-owned state (no-root installs, dev checkouts) keeps executing locally;
  delegation triggers only on `st_uid != getuid()`.

Inside the container the same code path runs and sees
`MCP_LAB_STATE_DIR=<state-root>/registry`, so the default backup directory
`<state-root>/backups` is identical host- and container-side.

## Backup

- Default destination: `<state-root>/backups/<backup-id>`; the directory is
  created by the CLI/container, never by the operator.
- Backup ID: `backup-<UTC compact timestamp>-<4 hex>`, stable and sortable.
- `create` estimates the source size and fails early when the destination
  filesystem lacks space.
- The SQLite snapshot keeps using the online backup API (consistent under WAL);
  runs and Codebase Memory are captured as today.
- `list` enumerates valid bundles (manifest schema 1) newest-first.
- `verify` defaults to the newest bundle and accepts an explicit ID or path.

## Restore

`restore <id|path>` is orchestrated and idempotent-safe:

1. Verify the archive and checksums before touching live data.
2. Reject an incompatible manifest/schema version.
3. Take the exclusive maintenance barrier (bounded wait), coordinating active
   write operations without stopping the whole stack.
4. Move the current state aside to `<state-root>/pre-restore-<stamp>` (saved
   for rollback) and restore registry, runs and CBM from the verified staging
   copy; ownership/permissions follow the restoring process automatically.
5. On any partial failure, move the saved state back so the original data
   stays available.
6. In a deployed stack the host CLI stops only the `mcp` service around the
   swap, restarts it, and probes Core, Broker and the index state before
   confirming.

## Diagnostics

`status` and `doctor` separate three layers and never mix them:

- **host environment** — OS, architecture, Docker CLI/socket, state-directory
  access as seen by the invoking user.
- **container runtime** — Compose service states, Core health, Broker health,
  MCP connectivity, probed honestly; an unreachable Core reports
  `unreachable`/`unknown`, never `healthy`.
- **developer components** — inventory, qualification and integrity taken
  from the live container when the deployment is running, otherwise from the
  host, with the source labelled. `developer_profile_status` is computed from
  that inventory; agent-side Superpowers counts through qualification and
  needs no binary.

`doctor` attaches to each finding: what was checked, where it ran, why the
warning arose, whether it is a real problem, and the operator action.