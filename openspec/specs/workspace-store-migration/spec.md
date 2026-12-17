# workspace-store-migration Specification

## Purpose

Relocate workspace-local Beads and OpenSpec data into MCP Lab private storage keyed
by the registered workspace UUID, so a moved or renamed checkout keeps its tasks and
requirements. Every migration is previewed, explicitly confirmed, atomic, and
reversible; the original directories are quarantined rather than deleted.

## Requirements

### Requirement: Previewed relocation of workspace-local stores

MCP Lab SHALL describe the exact relocation of `<workspace>/.beads` and
`<workspace>/openspec` into private storage before any directory changes, and apply
only the preview the operator confirms.

#### Scenario: Preview changes nothing

- **WHEN** an authorized operator previews a workspace holding workspace-local Beads or OpenSpec data
- **THEN** the preview reports each tree, its target path and a digest of its contents
- **AND** no directory, registry row or private store is created or modified

#### Scenario: Confirmation is required

- **WHEN** migration is requested without explicit confirmation
- **THEN** it is refused before any directory is touched

#### Scenario: A stale preview is refused

- **WHEN** either tree changed after the preview or the supplied digest does not match the current preview
- **THEN** the migration is refused and both original directories remain in place

#### Scenario: Competing layouts are refused

- **WHEN** a workspace-local store and a private store for the same workspace both exist
- **THEN** migration is refused and the operator reconciles the two histories first

#### Scenario: Nothing to migrate

- **WHEN** the workspace holds no workspace-local Beads or OpenSpec tree
- **THEN** the preview reports that there is nothing to migrate

### Requirement: Quarantine instead of deletion

MCP Lab SHALL move the original directories aside inside the workspace and verify
private copies before the registry binding changes, so no legacy data is ever deleted
by a migration.

#### Scenario: A successful migration

- **WHEN** a confirmed migration completes
- **THEN** the private Beads store and the private OpenSpec tree are selected by the workspace ID
- **AND** the original directories remain under the workspace as timestamped quarantines
- **AND** a private receipt records the preview digest, both targets, both quarantines and the prior registry binding

#### Scenario: A staged copy is verified

- **WHEN** a staged copy does not match its preview digest, is not a valid embedded Beads store, or does not select cleanly by workspace ID
- **THEN** the migration rolls back every rename and binding it started and leaves the originals in place

### Requirement: Reversible migration

MCP Lab SHALL restore a completed migration only while the private copy and the
quarantined original are still byte-identical to the digests recorded during migration.

#### Scenario: Rollback restores the legacy layout

- **WHEN** an operator confirms rollback of a migration whose copies are unchanged
- **THEN** each quarantined directory returns to its original workspace path
- **AND** the private copies and the receipt are removed so neither layout competes
- **AND** the registry binding recorded at migration is restored, including its Git anchor

#### Scenario: A changed private copy blocks rollback

- **WHEN** the private store changed after migration
- **THEN** rollback is refused, both copies and the receipt remain, and the operator exports the private store first

#### Scenario: A changed quarantine blocks rollback

- **WHEN** the quarantined original changed after migration
- **THEN** rollback is refused and both paths remain for inspection

#### Scenario: Only the ready marker the migration created is removed

- **WHEN** rollback completes
- **THEN** MCP Lab removes the Beads ready marker only when the migration created it
- **AND** a marker that already existed is left untouched

### Requirement: Quarantined stores stay out of Worker staging

MCP Lab SHALL exclude quarantined Beads and OpenSpec directories from the source copy handed to a test Worker, so private task history and database state never reach the bounded Worker filesystem.

#### Scenario: A Worker stages the sources only

- **WHEN** a Worker stages a workspace that still holds migration quarantines
- **THEN** the staged copy excludes every `.beads.migrated-*` and `openspec.migrated-*` directory
- **AND** the live `.beads` directory is excluded exactly as before

### Requirement: Migration runs as the state owner

MCP Lab SHALL perform workspace store migration through the ordinary CLI, delegating
to the Core container when the state root is container-owned, without the operator
editing ownership, permissions or Compose configuration.

#### Scenario: Container-owned state

- **WHEN** the state root is owned by the Core container
- **THEN** the CLI delegates preview, migration, status and rollback to the running Core and reports its result

#### Scenario: Status is read-only

- **WHEN** an operator asks for migration status
- **THEN** MCP Lab reports the recorded receipt or that the workspace was not migrated without changing any state
