## ADDED Requirements

### Requirement: Embedded Beads store access is scoped

The deployment host Core SHALL use the designated checkout's existing Beads database and coordination files. Writable project mounts SHALL be limited to that database and its two gate files.

#### Scenario: Read ready tasks through MCP

- **WHEN** an authorized client queries the registered MCP Lab workspace
- **THEN** the shared Beads adapter reads the authoritative ready queue through both existing gates
- **AND** the surrounding repository remains mounted read-only
