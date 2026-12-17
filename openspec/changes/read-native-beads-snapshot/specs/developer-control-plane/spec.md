## ADDED Requirements

### Requirement: Offline Rust task discovery

Rust qualification SHALL use pinned native Beads for task discovery on explicitly staged offline native snapshots and SHALL reject unknown workspaces, unsafe paths and executable drift.

#### Scenario: Dependency-aware discovery

- **WHEN** a caller requests ready tasks or searches a registered snapshot
- **THEN** Rust projects the bounded result of the matching native CLI read without writing to the original store

#### Scenario: Incomplete native setup

- **WHEN** a native snapshot lacks a trusted component or valid workspace
- **THEN** the call fails without using an alternative task ledger or provisioning a new store
