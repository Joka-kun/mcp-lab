# MCP Lab — Backup and Restore

Backup, list, verify and restore are ordinary user commands. No manual
`chown`/`chmod`, no `.env` or Compose edits, no special directories and no
full-stack stop.

## Create

```bash
./mcp-lab backup create
```

Captures the registry database, runs, private OpenSpec history and Codebase Memory data
under `<state-root>/backups/` with a stable sortable
ID and prints the ID and path. The command is safe against a running stack: it
takes the maintenance barrier, so active write operations briefly report that
the state is busy rather than corrupting the snapshot. Pass an explicit
destination to choose your own path:

```bash
./mcp-lab backup create /path/to/backup
```

The default bundle excludes live Beads databases. Include a quiesced native
export with `--beads-backup PATH` or use
`--sync-beads WORKSPACE_ID PRIVATE_BACKUP_DIR --beads-quiesced`
after stopping independent Beads writers.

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

With MCP interface v13, use `lab_backup(action="verify", reference=...)` for the selected backup.
Show the operator the exact reference and explain that restoring replaces the active registry.
Only after explicit approval call `lab_backup(action="restore", reference=..., confirmed=true)`
on a full connection. Restoring task databases is a separate operator action.

```bash
./mcp-lab restore <backup-id>
```

Restore accepts an ID or absolute path. It checks manifest and schema
compatibility, takes the exclusive maintenance barrier and verifies the
staged files before moving live directories. It saves the previous registry
under `<state-root>/pre-restore-<stamp>`, installs the staged registry, runs
and any captured Codebase Memory data, then moves the current migration
receipts (`registry/migrated/`) and external stores (`registry/beads/`) back
into the active registry. A delegated restore starts the `mcp` service again
on exit.

If a rename fails and completed moves can be reversed safely, the saved
directories move back. After success, `pre-restore-*` holds the previous registry
and optionally the previous index. Preserve both live directories separately
during a manual rollback. The migration receipts belong to the quarantined
workspace originals, not the snapshot. Restore refuses a snapshot that drops
or changes the registered path of a workspace with a live migration receipt.
A store rollback still checks both copies against the recorded digests.

Workspace store migration keeps the original Beads database in
`.beads.migrated-recovery/`. Older migrations used a timestamped
`.beads.migrated-*/` directory. Treat both as private data: do not commit or
share the quarantine. MCP Lab's own repository ignores those directories;
it does not change ignore rules in other projects. If a move was interrupted
before the external store was installed, recover the original before trying
to create a new store.

Tasks remain at their current revision. Restoring an older registry can
leave newer stores without a matching workspace ID. Keep those stores until
the original registrations have been recovered. For a lost disk or an
intentional rollback of tasks, use a separate native Beads backup. The
`backup restore-beads` command requires a managed export, the original
workspace ID and path, and quiesced writers.

After `backup restore-beads`, pinned Beads 1.3.4 points its next native backup
at the temporary restore copy, which MCP Lab removes. Before backing up again,
run the pinned `bd backup init <private-destination>` for the restored store
as its owner. Run from the registered workspace and set `BEADS_DIR` to that
workspace's actual store: its local `.beads` or `<registry>/beads/<workspace-id>`.
For `--beads-all`, use `<export-root>/<workspace-id>` for each restored store.
Never use a path inside the backup bundle as the destination. Check
`bd backup status --json` for the expected `dolt.backup_url`, then create and
verify a new managed backup.

### Interrupted restore

An interrupted restore leaves an owner-only `<registry>.restore-pending` file
beside the registry, not inside it. MCP Lab will not reopen or create the
registry or automatically remove this marker after an interruption. Only the
authorized operator acting as the state owner should inspect it on the host
with the services stopped. Its backup and rename paths describe the plan,
not the last completed move. Preserve the active, saved and staged copies,
and verify the registry and its live Beads and migration directories before
clearing the marker or restarting. Do not retry the restore, delete the
maintenance lock, or let a version that predates this guard open partial state.
You can still verify an explicit backup path without reopening the registry.

## Container-owned state

The installer gives the state root to the container identity (65532:65532). The
host CLI therefore runs backup, restore, list and verify inside the existing
Core container — via the running service, or a short-lived isolated process
when the stack is stopped — so the operations run as the correct owner. No
privileges are added to Core or Broker, the Docker socket is not given to any
new component, and the ownership checks are unchanged. Host-owned state (no-root
installs, dev checkouts) executes locally without delegation.

## What is backed up

- Registry SQLite database and run artifacts.
- Private OpenSpec stores, including their Git history. Backup and restore
  verify the history and check the files against the committed revision.
  Restore refuses a bundle that omits an active private
  specification store. The saved pre-restore registry includes previous versions.
- Codebase Memory files, including cache and receipts, except runtime locks.
- Optional native Beads exports. Use `backup create --beads-all DIR --beads-quiesced` for all initialized stores after stopping independent writers and configuring their backup remotes.

## What is not

- The checkout itself (Git owns source history).
- Broker data outside the registry, live Dolt databases, `.venv` and Docker images.
- User project data outside the state root.

## Scheduled backups

Any cron/systemd timer can run `./mcp-lab backup create`; the command is
idempotent and safe against a running stack for read-only state. Quiesce Beads
writers only when using `--sync-beads`.
