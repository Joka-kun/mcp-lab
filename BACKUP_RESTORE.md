# MCP Lab — Backup and Restore

Backup, list, verify and restore are ordinary user commands. No manual
`chown`/`chmod`, no `.env` or Compose edits, no special directories and no
full-stack stop.

## Create

```bash
./mcp-lab backup create
```

Captures the state root (registry SQLite, component receipts, Broker data,
Codebase Memory receipts) under `<state-root>/backups/` with a stable sortable
ID and prints the ID and path. The command is safe against a running stack: it
takes the maintenance barrier, so active write operations briefly report that
the state is busy rather than corrupting the snapshot. Pass an explicit
destination to choose your own path:

```bash
./mcp-lab backup create /path/to/backup
```

Beads stores can be included with `--beads-backup`; a managed workspace store
additionally requires `--sync-beads WORKSPACE_ID --beads-quiesced` after
stopping independent Beads writers.

## List

```bash
./mcp-lab backup list
```

Reports the available bundles newest-first with their ID, creation time, state
directory and file count.

## Verify

```bash
./mcp-lab backup verify            # the newest backup
./mcp-lab backup verify <id|path>  # a specific backup
```

Verifies checksums, the SQLite integrity check and archive structure without
restoring.

## Restore

```bash
./mcp-lab restore <backup-id>
```

Restores by ID (or absolute path). The restore is orchestrated and safe:

1. verifies the archive and checksums before touching live data;
2. rejects an incompatible manifest or schema version;
3. saves the current state aside to `<state-root>/pre-restore-<stamp>` for
   rollback;
4. takes the exclusive maintenance barrier, coordinating active writes without
   stopping the whole stack;
5. restores registry, runs and Codebase Memory from the verified staging copy;
6. in a deployed stack, restarts only the `mcp` service and probes Core, Broker
   and the index state before confirming.

If any step fails, the saved state is moved back so the original data stays
available. The previous state is retained under `pre-restore-*` until you
remove it.

## Container-owned state

The installer gives the state root to the container identity (65532:65532). The
host CLI therefore runs backup, restore, list and verify inside the existing
Core container — via the running service, or a short-lived isolated process
when the stack is stopped — so the operations run as the correct owner. No
privileges are added to Core or Broker, the Docker socket is not given to any
new component, and the ownership checks are unchanged. Host-owned state (no-root
installs, dev checkouts) executes locally without delegation.

## What is backed up

- `registry/` — SQLite execution journal, workspace registry, component receipts.
- `broker/` — Broker intents and audit trail.
- `codebase-memory/` — index receipts (not the rebuildable cache).
- Optional Beads stores.

## What is not

- The checkout itself (Git owns source history).
- Rebuildable caches (Codebase Memory index, `.venv`, Docker images).
- User project data outside the state root.

## Scheduled backups

Any cron/systemd timer can run `./mcp-lab backup create`; the command is
idempotent and safe against a running stack for read-only state. Quiesce Beads
writers only when using `--sync-beads`.