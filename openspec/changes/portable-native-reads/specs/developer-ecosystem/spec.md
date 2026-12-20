## ADDED Requirements

### Requirement: Portable bounded native reads

MCP Lab SHALL support read-only native Beads queries on registered stores whose mount topology prevents overlay mounts. It SHALL preserve the source store and use bounded verified private copies.

#### Scenario: Nested store mount
- **WHEN** a registered native store is mounted separately from its workspace
- **THEN** a verified private snapshot is used for read operations
- **AND** unsafe or changing trees are rejected

### Requirement: Bounded tracked Git status

MCP Lab SHALL return explicitly truncated tracked-only status when a full worktree scan cannot safely complete and tracked paths can be verified.

#### Scenario: Large ignored cache
- **WHEN** an ignored cache prevents the full worktree scan
- **THEN** tracked paths are validated and reported without untracked files
- **AND** the response does not claim the worktree is clean
