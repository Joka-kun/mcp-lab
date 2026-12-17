# backup-restore Specification

## Purpose
MCP Lab state (registry, runs, Codebase Memory) is backed up, listed, verified
and restored through the ordinary `./mcp-lab` CLI. State operations run as the
correct owner — delegated to the Core container when the state root is
container-owned — so the operator never edits ownership, permissions,
environment or Compose files and never stops the whole stack. Restore verifies
the archive first, keeps a pre-restore save for rollback, and recovers on
partial failure.

## Requirements

### Requirement: One-command backup of MCP Lab state

MCP Lab SHALL create, list and verify state backups through the ordinary
`./mcp-lab` CLI without the operator editing ownership, permissions,
environment files, Compose files, or stopping the whole stack.

#### Scenario: An operator creates a backup with the default destination

- **WHEN** the operator runs `./mcp-lab backup create`
- **THEN** MCP Lab creates the backup under the state root's `backups`
  directory with a stable sortable ID and prints the ID and path
- **AND** the backup directory is created by the command, not by the operator

#### Scenario: An operator lists and verifies backups

- **WHEN** the operator runs `./mcp-lab backup list` or
  `./mcp-lab backup verify`
- **THEN** list reports the available bundles newest-first and verify checks
  the newest bundle (or an explicit ID or path) without restoring

#### Scenario: The destination filesystem lacks space

- **WHEN** the destination filesystem cannot hold the estimated state size
- **THEN** create fails before copying with an actionable message and leaves
  the live state untouched

### Requirement: Backup runs as the state owner

MCP Lab SHALL perform backup and restore operations as the owner of the state
root, delegating to the Core container when the state root is owned by the
container identity, without granting Core or Broker new privileges and without
a new Docker socket consumer.

#### Scenario: The state root is container-owned

- **WHEN** the operator runs a backup command and the state root is owned by
  the container identity with Docker available
- **THEN** the CLI runs the same command inside the existing Core image, via
  the running service or a short-lived isolated process
- **AND** the operation succeeds without manual chown, chmod, env edits or a
  full-stack stop

#### Scenario: The state root is host-owned

- **WHEN** the state root is owned by the invoking user
- **THEN** the command executes locally without Docker delegation

### Requirement: Consistent SQLite and WAL snapshots

MCP Lab SHALL capture the registry database as a consistent snapshot under the
maintenance barrier, including when the database is in WAL mode, and SHALL
leave the source data unmodified by a backup.

#### Scenario: A backup runs while the database has WAL content

- **WHEN** create runs against a live WAL-mode registry
- **THEN** the snapshot passes a SQLite integrity check and reflects a single
  consistent point in time

### Requirement: Orchestrated safe restore

MCP Lab SHALL restore a backup by ID or path, verifying the archive before
mutating data, checking schema compatibility, saving the current state,
coordinating active writes, restoring registry, runs and Codebase Memory,
recovering on partial failure and confirming the result.

#### Scenario: Restore over existing state

- **WHEN** the operator runs `./mcp-lab restore <backup-id>` over a live
  state root
- **THEN** the current state is saved aside for rollback before the swap
- **AND** registry, runs and Codebase Memory are restored with their owners
  and permissions intact

#### Scenario: Restore fails partway

- **WHEN** any restore step fails after the current state was saved aside
- **THEN** MCP Lab moves the saved state back so the original data remains
  available and reports the failure

#### Scenario: The bundle is corrupt or incompatible

- **WHEN** the archive checksums fail or the manifest/schema version is not
  supported
- **THEN** restore rejects it before changing any data

### Requirement: Full native Beads export in one bundle

MCP Lab SHALL sync each registered workspace's initialized Beads store into a private
export directory and bundle the result keyed by workspace UUID, using only native
Beads backup commands.

#### Scenario: Every initialized store is captured

- **WHEN** an operator creates a backup with the multi-workspace Beads export after confirming independent writers are quiesced
- **THEN** each registered workspace with an initialized store is synced into `<export>/<workspace-id>` and copied into `beads/<workspace-id>` in the bundle
- **AND** the manifest records the workspace ID, its registered path and the backup remote for each store

#### Scenario: A store without its private remote fails closed

- **WHEN** a store's native backup remote is not the private export subdirectory for that workspace
- **THEN** the backup fails before publishing the bundle and names the exact remote the operator must set
- **AND** MCP Lab never rewrites a live store's backup remote

#### Scenario: Unconfirmed sync is refused

- **WHEN** Beads does not confirm a backup sync for a workspace
- **THEN** the backup fails and no bundle is published

#### Scenario: Workspaces without a store are reported

- **WHEN** a registered workspace has no initialized Beads store
- **THEN** the export skips it and records it in the manifest, and list reports the captured store count

#### Scenario: Exactly one Beads source per backup

- **WHEN** an operator requests more than one Beads source in the same command
- **THEN** the command is refused before any data is read

#### Scenario: Restore targets one workspace

- **WHEN** an operator restores Beads for one workspace from an export bundle
- **THEN** only that workspace's export is staged and restored, and the bundle entry must match the original registered workspace
