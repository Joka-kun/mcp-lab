# Backup and recovery

MCP Lab stores its workspace registry, workflow records and attempt history in SQLite. The files under the same state directory include queued inputs, patches, logs and review receipts. Back them up together. Beads keeps task and dependency state in the registered repository's Dolt database. Use the bundled `bd backup` commands for that database. Retain the Git revisions and worker image referenced by pending runs. Keep deployment credentials in their existing separate secret store.

## Execution state

Run `mcp-lab backup create /absolute/new-bundle` to capture SQLite and workflow
artifacts under the maintenance lock. An active operation can make backup
report that the state is busy. Run `mcp-lab backup verify /absolute/new-bundle`
to check file checksums and SQLite integrity. Backup maintenance also removes
marked submission files with no committed SQLite run. Recorded runs and
legacy receipts remain in the snapshot. Disposable checkout files left by
review or delivery are removed under the maintenance lock. Review logs
remain available.

Before restoring, stop MCP Lab and move the current state directory aside for
rollback. Set `MCP_LAB_STATE_DIR` to the original absolute path and run
`mcp-lab backup restore /absolute/new-bundle`. The command verifies and stages
the snapshot before publishing it. Check the registry and `mcp-lab workflow
status RUN_ID` before restarting the coordinator. Keep the previous state
until the restored runs and artifacts have been checked.

## Managed Beads capture and restore

For a registered workspace with embedded Beads, configure its private local
native backup directory once using the pinned `bd backup init`. Stop
independent Beads writers and leave them stopped until the operation completes.
Capture both stores from the MCP Lab CLI:

```sh
mcp-lab backup create /absolute/new-bundle \
  --sync-beads WORKSPACE_ID /absolute/private-native-backup --beads-quiesced
mcp-lab backup verify /absolute/new-bundle
```

MCP Lab checks that the directory matches Beads' local configuration, syncs its
database under the exclusive maintenance lock, and records the originating
workspace in the bundle. Keep both backup directories outside the project and
active MCP Lab state. The operator confirmation covers any process that writes
to Beads independently of MCP Lab.

To restore both stores, stop writers and retain a fresh pre-restore backup of
both stores for rollback. Restore MCP Lab state at its original path as above.
Then restore Beads into the original registered workspace:

```sh
mcp-lab backup restore-beads /absolute/new-bundle \
  --workspace-id WORKSPACE_ID --beads-quiesced
```

The two restores are separate steps. Resume writers after both are verified.


For a bundle made with an existing native export using
`backup create --beads-backup DIRECTORY`, use the pinned
`bd backup restore BUNDLE/beads --force` in the matching workspace after
verifying the bundle. Keep both stores quiesced between the native export
and bundle capture.

The [Docker host acceptance script](../scripts/ci/accept_workflow.sh) exercises
these recovery checks in disposable Local and Hybrid repositories.

## Rehearse a Docker upgrade

Build the candidate from the revision you intend to deploy. On the Docker
host, run the rehearsal with the installed image and the locally built image:

```sh
MCP_LAB_BASELINE_IMAGE=installed-image \
MCP_LAB_CANDIDATE_IMAGE=candidate-image \
  scripts/ci/accept_upgrade.sh
```

The rehearsal pins both local image IDs, creates a disposable volume, and
uses the installed image to verify a fixture run. It snapshots the stopped
baseline state, starts the candidate offline on the same volume, checks the
existing receipt and validates a candidate backup. It then restores the
baseline state and verifies that the installed image sees the original run
without the candidate's new run. The temporary volume is removed on exit.

## Managed Compose update

From a clean checkout on the Docker host, run:

```sh
scripts/compose-update.sh --confirm
```

The script validates Compose configuration, records the currently running
image ID, retains it as `mcp-lab:rollback`, builds and rehearses the candidate
on disposable state, then stops the service and snapshots the persistent state
volume. It starts the candidate and checks Core readiness and bundled
component health. If either check fails, it restores the prior image and the
snapshot before restarting the service. It never removes the persistent
volume. Successful and rolled-back attempts are appended to the private
`update-history.jsonl` in that volume. The backup bundle and prior image tag
remain available for operator-directed recovery.

The command changes the local Compose service and therefore requires the
explicit `--confirm` flag. It builds from the selected checkout.
