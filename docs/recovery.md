# Backup and recovery

MCP Lab stores its workspace registry, workflow records and attempt history in SQLite. The files under the same state directory include queued inputs, patches, logs and review receipts. Back them up together. Beads keeps task and dependency state in the registered repository's Dolt database. Use the bundled `bd backup` commands for that database. Retain the Git revisions and worker image referenced by pending runs. Keep deployment credentials in their existing separate secret store.

The Host Execution Broker persists its worker intents, aggregate resource
reservations and audit rows in its own SQLite store under the broker data
directory (separate from the Core state database). A restarted broker
reconciles without replaying work: orphaned containers are removed, in-flight
intents are marked interrupted, and every persisted reservation is dropped as
orphaned, so no aggregate budget leaks after a crash. See
[docs/execution-broker.md](execution-broker.md).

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

## Infrastructure operation recovery

Infrastructure operations follow a durable intent journal in SQLite
(`infrastructure_plans`, `infrastructure_runs`, `infrastructure_leases` and the
append-only `infrastructure_events` table). The intent, the argument digest and
the resource lease are committed before any side effect, so a crash can never
lose the record of an operation that started.

Recovery semantics:

- **Idempotent intents.** Each plan is keyed by an idempotency key bound to one
  exact operation and argument digest. Re-sending the same key returns the same
  plan; a different operation under the same key is rejected.
- **Single-use confirmations.** Destructive and critical plans consume a
  one-time confirmation token bound to that exact plan. Replayed, stale or
  modified confirmations are rejected, and pending confirmations are cancelled
  when target identity, permissions or rootful acceptance change. The token is
  returned once at plan creation and only its digest is stored, so a caller
  that loses the token before confirming must let the plan expire or re-plan
  under a new idempotency key.
- **Lease serialization.** One lease per target and resource key serializes
  concurrent operations on the same resource. A second operation on a leased
  resource fails while the lease is live.
- **Restart reconciliation.** A run left marked running whose lease has expired
  or gone belongs to a dead process. Run `reconcile_interrupted_runs` (or the
  CLI equivalent) after a restart: each orphan is observed through the provider
  adapter's reconcile call. An observed effect completes the plan; otherwise the
  plan is marked interrupted and must be planned again. Destructive and critical
  work is never replayed automatically, and there is no exactly-once promise for
  non-idempotent operations.
- **Fail-closed audit.** If audit persistence fails, state-changing operations
  fail closed; completed results are stored with their digest, and failures are
  recorded with their error code.
