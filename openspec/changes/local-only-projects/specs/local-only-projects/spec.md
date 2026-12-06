# Delta: local-only-projects

## ADDED Requirements

### Requirement: Local-only project support

MCP Lab SHALL support a project that is a plain directory with no Git
repository, requiring no `git init`, remote, commit, pull request or `.git`
directory at any stage. Such a project SHALL be registerable by an explicit
local path, analyzable, taskable, and editable, with its changes represented as
a recoverable snapshot, a file-level diff, and an apply/rollback pair. The
absence of Git SHALL NOT be treated as a project error.

#### Scenario: A plain directory is registered and executed without Git

- **WHEN** a Local-only project is registered and an engineering task runs on
  it
- **THEN** the system snapshots the project before changes, runs the worker
  against a work area, and reports the result as a file-level diff
- **AND** no stage requires Git, a remote, a commit or a pull request

#### Scenario: Changes are applied or rolled back by policy

- **WHEN** a Local-only task completes
- **THEN** the user can apply the verified file changes to the project, or roll
  the project back to the pre-change snapshot
- **AND** the result is an applied change set, a diff or an exported patch,
  not a required Git commit

### Requirement: Project snapshot and recovery

MCP Lab SHALL provide a recoverable snapshot of a project directory taken
before changes, a file-level diff between two trees, and a mirror operation
that applies a work area to the project or rolls the project back to a
snapshot. Snapshots SHALL exclude caches, build artifacts and dependency trees
without excluding project sources, SHALL be bounded by byte and file-count
limits, and SHALL leave no partial destination on failure. Mirroring SHALL
never delete excluded paths from the project.

#### Scenario: A snapshot is a bounded recoverable point

- **WHEN** a snapshot is created for a project
- **THEN** caches, build artifacts and dependencies are excluded and sources
  are captured
- **AND** exceeding the byte or file bound is a typed refusal with no partial
  snapshot left behind

#### Scenario: Rollback preserves what a snapshot never captured

- **WHEN** a project is rolled back to a snapshot
- **THEN** tracked files are restored and files added after the snapshot are
  removed
- **AND** excluded paths present in the project (caches, dependencies) are left
  untouched

#### Scenario: A diff reports file-level changes

- **WHEN** two project trees are compared
- **THEN** added, removed and modified files are listed by relative path, with
  a bounded unified diff for modified text files
- **AND** excluded paths never appear in the diff