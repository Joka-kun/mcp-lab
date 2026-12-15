## ADDED Requirements

### Requirement: Explicit workspace orientation
The server SHALL advertise how to select a workspace, discover authorized entry points, check metadata and graph freshness, find ready work and follow both directions of native task dependencies. This read SHALL NOT create task or specification stores.

#### Scenario: An agent has selected a workspace
- **WHEN** the agent requests orientation with the registered ID
- **THEN** it receives scoped readiness and next actions without receiving credentials or source bodies

#### Scenario: A graph is unavailable
- **WHEN** a checkout is dirty or coverage is unverified
- **THEN** the server withholds graph recommendations until exact coverage is checked

### Requirement: Uncapped task discovery
Task search SHALL support nonnegative limits without a maximum row count, zero for all, and an offset, while preserving process and transport protections.

#### Scenario: A client requests more than fifty tasks
- **WHEN** a client requests one hundred matching tasks from a store containing more than one hundred
- **THEN** it receives one hundred tasks and can request the remainder by offset

### Requirement: Optional external feedback
The operator adapter SHALL skip disabled GitHub Issues and preserve errors from unrelated operations.

#### Scenario: Issues are disabled
- **WHEN** repository metadata reports disabled Issues
- **THEN** the CLI reports the disabled feature without querying issues

### Requirement: Explicit registry restore
The MCP restore operation SHALL require full access, a specific backup reference and explicit confirmation.

#### Scenario: Missing consent
- **WHEN** a restore request omits confirmation
- **THEN** the live registry remains unchanged
