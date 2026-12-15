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

### Requirement: Scout navigation across verified files
Graph tools SHALL support the pinned upstream query ranges and return a usable search continuation after filtering rows to verified files.

#### Scenario: An agent searches a multi-module area
- **WHEN** more than eight paths have verified coverage and the native search returns another page
- **THEN** the agent can continue from the unfiltered offset even when all rows in the current page were excluded

### Requirement: Durable cross-chat handoff
MCP Lab SHALL expose unfinished runs within their registered workspace and allow the current attempt owner to persist progress and an optional private draft independently of the chat.

#### Scenario: Another session continues the task
- **WHEN** a session saves a checkpoint and releases its task or its lease expires
- **THEN** a new session can discover the run, claim the same task, read the saved next step and recover the exact saved draft with a new attempt
- **AND** the superseded attempt cannot access or change the draft

#### Scenario: Work is combined
- **WHEN** an agent needs several independent candidates together
- **THEN** the agent is directed to preview compatible reviewed runs and verify the combined tree separately before publication

#### Scenario: No manual handoff
- **WHEN** a chat disappears without releasing its task
- **THEN** a subsequent successful claim SHALL return the saved checkpoint automatically without requiring a user to copy state, tokens or instructions
- **AND** submitted MCP patches SHALL become recoverable before verification starts
