# MCP Lab — Backup and Restore

## Create

```bash
./mcp-lab backup create /path/to/backup.tar.gz
```

The backup captures the state root (registry SQLite, component receipts,
Broker data, Codebase Memory receipts) with checksums and a SQLite
`quick_check`. Beads stores can be included with `--beads-backup`; a managed
workspace store additionally requires `--sync-beads WORKSPACE_ID --beads-quiesced`
after stopping independent Beads writers.

## Verify

```bash
./mcp-lab backup verify /path/to/backup.tar.gz
```

Verifies checksums and archive integrity without restoring.

## Restore

```bash
./mcp-lab stop
./mcp-lab backup restore /path/to/backup.tar.gz
./mcp-lab start
```

Restore replaces the state root contents in place. The procedure is qualified
on the live stack (snapshot of thousands of state files, restore into the
original state path, workspaces/runs/CBM receipts intact); see
[docs/recovery.md](docs/recovery.md) for the tested procedure and rollback.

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
idempotent and safe against a running stack for read-only state. Quiesce
Beads writers only when using `--sync-beads`.