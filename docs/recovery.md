# Backup and recovery

MCP Lab stores its workspace registry, workflow records and attempt history in SQLite. The files under the same state directory include queued inputs, patches, logs and review receipts. Back them up together. Beads keeps task and dependency state in the registered repository's Dolt database. Use the bundled `bd backup` commands for that database. Retain the Git revisions and worker image referenced by pending runs. Keep deployment credentials in their existing separate secret store.

## Backup

1. Stop the MCP server and all writers to the selected MCP Lab state directory. Suspend queue coordinators, reviews, delivery and registry changes for that state. Leave other state directories running.
2. In each selected Beads workspace, configure a private backup location with `bd backup init /absolute/private/path` if needed and run `bd backup sync` using the pinned executable. Keep the backup outside the workspace.
3. Copy the complete quiesced state directory with `cp -a` into a fresh private destination. This preserves SQLite companion files, workflow artifacts, owner and modes. Record the canonical state and workspace paths, the MCP Lab revision and the worker image reference.

## Restore and rollback

1. Keep writers stopped and retain the current database and artifacts separately. Move the state directory aside before copying the snapshot into its original canonical location. Preserve owner-only permissions. Existing workflow receipts and registered workspaces use absolute paths.
2. Restore each Beads backup in the matching workspace using the same pinned `bd backup restore /absolute/private/path --force` command. The restore replaces database contents. Keep a pre-restore backup to reverse it.
3. Verify task IDs and readiness in Beads and use `mcp-lab workflow status RUN_ID` to check the restored run. Start the coordinator against the restored directory to recover an interrupted attempt. Verify the resulting attempt history and artifact paths.
4. To roll back a restore, stop writers again and put back the pre-restore state and Beads backup. Verify the original run status before restarting.

The [Docker host acceptance script](../scripts/ci/accept_workflow.sh) exercises this procedure in disposable Local and Hybrid repositories with a prepared worker image and its bundled binaries.


## Managed MCP Lab state snapshot

Run `mcp-lab backup create /absolute/new-backup` to capture SQLite and workflow artifacts under the maintenance lock. The command reports a busy state when an operation already holds the lock. Run `mcp-lab backup verify /absolute/new-backup` to check the file manifest and SQLite integrity. Use the Beads backup procedure above for its independent database.

For a restore, stop MCP Lab and move the current state directory aside for rollback. Set `MCP_LAB_STATE_DIR` to the original absolute path and run `mcp-lab backup restore /absolute/new-backup`. The command verifies and stages the snapshot before placing it at the original path. Retain the previous directory until the restored registry and runs have been checked.


To include Beads in the verified bundle, stop writers to the selected Beads store,
run `bd backup sync` into a private directory, and pass that directory as
`--beads-backup DIRECTORY` to `mcp-lab backup create`. Keep both stores quiesced
between those commands. After verifying the bundle, use `bd backup restore
BUNDLE/beads --force` in the matching Beads workspace. MCP Lab's restore command
validates the included Beads files before restoring its own state.
