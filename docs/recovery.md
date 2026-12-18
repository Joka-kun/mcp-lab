# Backup and recovery

MCP Lab stores its workspace registry, workflow records and attempt history in SQLite. The files under the same state directory include queued inputs, patches, logs and review receipts. Back them up together. Beads keeps task and dependency state in one Dolt database per registered workspace. MCP Lab reuses `<workspace>/.beads` when present; otherwise the database lives in the private external store `beads/<workspace-id>` under MCP Lab state, selected through `BEADS_DIR`. Use the bundled `bd backup` commands for that database. Retain the Git revisions and worker image referenced by pending runs. Keep deployment credentials in their existing separate secret store.

The Host Execution Broker persists its worker intents, aggregate resource
reservations and audit rows in its own SQLite store under the broker data
directory (separate from the Core state database). A restarted broker
reconciles without replaying work: orphaned containers are removed, in-flight
intents are marked interrupted, and every persisted reservation is dropped as
orphaned, so no aggregate budget leaks after a crash. See
[docs/execution-broker.md](execution-broker.md).

## Execution state

Run `mcp-lab backup create` to capture SQLite and workflow artifacts under the
maintenance lock into `<state-root>/backups/` with a stable ID (or pass an
explicit destination). An active operation can make backup report that the
state is busy. Run `mcp-lab backup verify` (newest) or
`mcp-lab backup verify <id|path>` to check file checksums and SQLite
integrity. Backup maintenance also removes marked submission files with no
committed SQLite run. Recorded runs and legacy receipts remain in the snapshot.
Disposable checkout files left by review or delivery are removed under the
maintenance lock. Review logs remain available.

Restore with `mcp-lab restore <backup-id>` (or an absolute path). The command
verifies and stages the snapshot before publishing it, saves the current state
aside to `<state-root>/pre-restore-<stamp>` for rollback, and takes the
exclusive maintenance barrier so active writes are coordinated without
stopping the whole stack. In a deployed stack it restarts only the `mcp`
service and probes Core, Broker and the index state before confirming. If any
step fails, the saved state is moved back so the original data stays
available. Check the registry and `mcp-lab workflow status RUN_ID` after a
restore; keep the `pre-restore-*` state until the restored runs and artifacts
have been checked.

## Managed Beads capture and restore

For a registered workspace with an initialized Beads store (project-local or
external), configure its private native backup directory once using the pinned
`bd backup init`. Stop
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

To capture every registered workspace in one bundle, point each store's native
backup remote at its own subdirectory of one private export root and pass that
root:

```sh
mcp-lab backup create /absolute/new-bundle \
  --beads-all /absolute/private-beads-export --beads-quiesced
```

MCP Lab syncs each initialized store under the exclusive maintenance lock and
refuses a store whose configured remote is not `EXPORT_ROOT/WORKSPACE_ID`; it
never rewrites a live store's remote, so the refusal names the exact URI to set.
Workspaces without an initialized store are reported in the manifest. Restoring
such a bundle uses the same `backup restore-beads` command and stages only the
selected workspace from `bundle/beads/`.

To move legacy workspace-local `.beads` and `openspec` trees into private state,
use `mcp-lab workspace store-migrate` and its rollback; see the workspace section
in [README](../README.md). Quarantine and receipt paths are recorded before the
move, and rollback requires both the private copy and the quarantine to be
unchanged.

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

For a Compose Broker sidecar, preflight refuses a missing or unhealthy Broker,
a different image identity, active Workers, or the legacy `--include-broker`
flag before tagging images or stopping services. After Core stops, it checks
Broker reservations again, stops Broker, then captures registry and separate
checksummed Broker SQLite backups. The same candidate image is used to start
both services; startup checks their image identities and Broker connectivity.
Rollback stops both, verifies and restores the Broker snapshot and registry,
and starts the baseline pair. Failed candidate database files are retained.
This procedure requires disposable two-service deployment qualification before
production use, including compatibility of the selected Compose configuration
with the rollback image. Do not run self-update over the connection it stops.

The script validates Compose configuration, records the currently running
image ID, retains it as `mcp-lab:rollback`, builds and rehearses the candidate
on disposable state, then stops the service and snapshots the persistent state
volume. It starts the candidate and checks Core readiness and bundled
component health. If either check fails, it attempts to restore the prior image
and snapshot before restarting the service. It never removes the persistent
volume. Successful and rolled-back attempts are appended to the private
`update-history.jsonl` in that volume. The backup bundle and prior image tag
remain available for operator-directed recovery.

Keep other Core processes and independent Beads writers stopped throughout a
managed update. The registry snapshot excludes private Beads stores and
migration receipts. If either is present during automatic rollback, Core and
the Compose Broker stay stopped and the active state is left in place. Keep
the registry and snapshots, and verify Beads format compatibility before
starting a recovery image. Do not point an older Beads version at a store
upgraded by a newer version.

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
## Core+Broker deployment transactionality (2026-12-08, commit 34136599)

The unified deployment script (`scripts/compose-update.sh --include-broker`) ensures Core and Broker remain compatible throughout the update lifecycle. The rollback mechanism now tracks when the broker update **starts** (not just when it completes) to prevent inconsistent states.

### Critical fix: broker_update_started flag

**Problem**: The previous implementation set `broker_updated=true` only after successful health verification. If the broker update failed **during** rsync, chown, or systemd restart, the flag remained false and rollback was skipped, leaving the broker in an inconsistent state.

**Solution**: Added `broker_update_started` flag set immediately after broker backup creation (line 64). Rollback now triggers on **any** failure after backup, regardless of which step failed:
- rsync failure
- chown failure  
- systemd restart failure
- health check failure

**Core update abort**: If the broker update fails, the script aborts before updating Core, preventing Core+Broker incompatibility:
```bash
if ! update_broker; then
    echo "ERROR: Broker update failed. Aborting Core update to maintain compatibility." >&2
    exit 1
fi
```

### Rollback verification

After broker rollback, the script verifies broker health via socket:
```python
# Check broker health after rollback
if not verify_broker_health():
    echo "WARNING: Broker rollback completed but health verification failed." >&2
```

This ensures the broker is actually restored to a working state, not just that files were copied back.

### Deployment sequence (with --include-broker)

1. **Preflight**: Environment variables, socket permissions, broker health, registry state, workspace validation
2. **Baseline capture**: Record current Core image ID, tag as `mcp-lab:rollback`
3. **Core build**: Build candidate image, verify identical to baseline check
4. **Rehearsal**: Run `accept_upgrade.sh` with baseline and candidate images
5. **Core stop**: Stop Core container (`docker compose stop mcp`)
6. **State backup**: Create verified backup of persistent state volume
7. **Broker update**: 
   - Backup current broker source to `/var/lib/mcp-lab/.state/broker-backup-{stamp}`
   - Set `broker_update_started=true` (CRITICAL: this is the rollback trigger point)
   - rsync new broker source
   - chown to mcp-lab-broker:mcp-lab
   - systemctl restart mcp-lab-broker.service
   - Wait 2s for broker startup
   - Verify health via socket (`{"operation": "health"}`)
8. **Core update**: Start new Core container, verify readiness and component health
9. **Audit**: Record successful update in `update-history.jsonl`

### Failure scenarios covered

| Failure point | Rollback action | Core state | Broker state |
|---------------|-----------------|------------|--------------|
| Broker rsync fails | Restore broker from backup | Not updated | Restored |
| Broker chown fails | Restore broker from backup | Not updated | Restored |
| Broker systemd restart fails | Restore broker from backup | Not updated | Restored |
| Broker health check fails | Restore broker from backup | Not updated | Restored |
| Core rehearsal fails | Restore Core image + state | Restored | Not updated |
| Core health check fails | Restore Core image + state | Restored | Restored (if updated) |

**Key guarantee**: At no point are Core and Broker left in incompatible versions. If broker update fails, Core update is aborted. If Core update fails after successful broker update, both are restored to baseline.

### Fault injection testing (NOT RUN)

Comprehensive fault injection testing requires an isolated test environment separate from production. The code fixes are complete and unit-tested, but real-world fault injection verification is a separate production readiness task.

**Recommended test scenarios**:
- Inject rsync failure during broker source copy
- Inject chown failure after rsync
- Inject systemd restart failure (e.g., invalid unit file)
- Inject health check timeout (broker starts but socket unreachable)
- Inject Core container startup failure after successful broker update

Each scenario should verify:
1. Rollback triggers correctly
2. Broker source restored to original state
3. Broker service restarted and healthy
4. Core remains at baseline (if broker update failed)
5. Both Core and Broker restored to baseline (if Core update failed)
6. Audit log records the rollback event
7. No orphan containers or reservation leaks

The deployment script is safe to use in production once these fault injection tests pass in an isolated environment.

## Configuring native Beads backup remotes

`backup create --beads-all <export-dir> --beads-quiesced` only syncs a store whose native
backup remote is exactly `<export-dir>/<workspace-id>`. MCP Lab never rewrites a live store's
remote, so the operator configures it first, with the live stack stopped:

```sh
docker run --rm --user <core-uid>:<core-uid> \
  -v <projects-root>:<projects-root>:rw \
  -v <state-root>:<state-root>:rw \
  --entrypoint <components-root>/components/beads/<version>/<platform>/bin/bd \
  --sandbox backup init <export-dir>/<workspace-id>
```

Run it once per initialized store with `BEADS_DIR` pointing at that store. A legacy store
mounted read-only inside Core needs three more owner-only paths prepared by the operator and
mapped writable: the backup directory, the backup lock and the Dolt backup pointer
(`.beads/backup`, `.beads/backup.lock`, `.beads/dolt-backup.json`). The store root itself stays
read-only, so Core cannot rewrite repo metadata; native backup is the only writer inside it.
`experiments/core-rs/target/debug/plan-beads-access` plans those mounts and refuses a store whose artifacts are only
partly prepared. The bundle records stores without an initialized store as skipped; a store
with a store but the wrong remote aborts the backup instead of shipping a partial snapshot.

## Busy maintenance barriers

The registry maintenance barrier is held exclusively by a backup, restore or store migration
for its whole duration. `backup create --beads-all` syncs the native Beads stores before
taking that barrier, so a multi-workspace export never makes the registry unreadable.

A busy barrier is a retryable condition (`mcp_lab.state.StateBusy`), not a lost operation:

- the MCP tools report it as a tool error naming the busy state, and the session survives;
- the Core worker queue waits and retries. Ending the queue on a busy barrier restarts the
  Core container for the whole duration of a backup; a one-shot `workflow worker --once`
  gives up after 30 waits and exits non-zero.

`workflow worker --jobs 0` is the Core container's main process, so a busy barrier must never
propagate out of its dispatch loop.
