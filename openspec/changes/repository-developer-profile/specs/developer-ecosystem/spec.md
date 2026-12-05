## ADDED Requirements

### Requirement: Reproducible engineering tracker bootstrap

A clean MCP Lab Git checkout SHALL provide an explicit initial setup for its engineering Beads tracker using the repository policy and pinned native component.

#### Scenario: An operator initializes a designated checkout

- **WHEN** the pinned Beads executable is verified and the operator runs repository bootstrap
- **THEN** the local store contains the versioned seed backlog with its stable IDs and dependencies
- **AND** tracked repository files and commit history are preserved

#### Scenario: An operator repeats setup

- **WHEN** the same workspace already contains an initialized Beads store
- **THEN** bootstrap preserves its current task state
