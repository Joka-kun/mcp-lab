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
