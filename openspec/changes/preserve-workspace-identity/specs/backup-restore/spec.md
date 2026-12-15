## Purpose

Capture every registered workspace's Beads history in one bundle using the native
backup mechanism, so recovery does not depend on one workspace being selected at a
time.

## ADDED Requirements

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
