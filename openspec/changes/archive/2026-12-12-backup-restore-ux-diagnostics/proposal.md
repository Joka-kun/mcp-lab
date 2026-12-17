# Backup/Restore one-command UX and honest host diagnostics

Make the final operational surface of MCP Lab v0.2.3 usable by an ordinary
operator: backup, restore, status and doctor through the single `./mcp-lab`
CLI, with no manual ownership, permission, environment or Compose edits and no
full-stack stop.

## Why

Backup and restore already work, but only through a manual procedure: stop the
stack, `chown`/`chmod` the state root, temporarily repoint `MCP_LAB_STATE_DIR`,
run the command, then restore the container identity. The root cause is that
the installer gives the state root to the container identity (65532:65532,
mode 2710) while the host CLI's ownership checks require the invoking user, so
the host CLI cannot safely touch container-owned state. Separately, `status`
reports `partial`/`partial` and a hardcoded `core_status: ready` on the host
because developer components live inside the containers and Core reachability
is never probed, so an ordinary user reads a healthy installation as broken.

## What changes

- `mcp_lab.backup` gains a default backup directory under the state root,
  stable backup IDs, `list`, and an orchestrated `restore` that verifies the
  archive first, checks schema compatibility, saves the current state, takes
  the maintenance barrier, restores registry/runs/CBM, recovers on partial
  failure and confirms the result.
- The host CLI delegates state operations to the running (or a short-lived)
  Core container whenever the state root is owned by the container identity,
  so operations run as the correct owner without extra privileges, without a
  new Docker socket consumer and without weakening ownership checks.
- `mcp_lab.status`/`mcp_lab.diagnostics` report a layered picture — host
  environment, container runtime, developer components — probe Core and Broker
  reachability honestly, and compute `developer_profile_status` from the
  container-side inventory when the deployment is live.
- `doctor` explains what was checked, where, why any warning arose, whether it
  is a real problem and what the operator can do.

## Capabilities

### Added capabilities

- `backup-restore`: one-command backup, list, verify and restore of MCP Lab
  state, including container-owned state, with consistent SQLite/WAL snapshots
  and safe partial-failure recovery.

### Modified capabilities

- `core-status`: the host status and doctor views separate host, container
  runtime and developer components, report Core/Broker reachability honestly
  and keep `developer_profile_status` consistent with the live container.

## Impact

- Affected code: `src/mcp_lab/backup.py`, `src/mcp_lab/state.py`,
  `src/mcp_lab/cli.py`, `src/mcp_lab/status.py`, `src/mcp_lab/diagnostics.py`,
  `src/mcp_lab/deploy.py`.
- Affected docs: `BACKUP_RESTORE.md`, `QUICKSTART.md`, `TROUBLESHOOTING.md`,
  `README.md`, `CHANGELOG.md`, `ROADMAP.md`, `docs/recovery.md`.
- No change to the MCP protocol, the sidecar-broker architecture, pinned
  component versions, rootless/Worker isolation or the Docker socket surface.
- The deployment host and its production state are untouched.