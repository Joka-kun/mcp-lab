## ADDED Requirements

### Requirement: Minimal canonical MCP Core

MCP Lab SHALL provide one canonical MCP Core that owns product-specific tool registration, validation, authorization and structured responses.

#### Scenario: Local agent connection
- **WHEN** a compatible local agent starts MCP Lab using STDIO
- **THEN** it SHALL discover the canonical product tools without a second gateway

#### Scenario: ChatGPT connection
- **WHEN** the operator configures the official OpenAI tunnel-client
- **THEN** the tunnel-client SHALL launch the same canonical MCP server over STDIO

### Requirement: Profile lifecycle

MCP Lab SHALL provide a shared lifecycle model for Core, Developer, Infrastructure and Full profiles.

#### Scenario: Developer profile installation
- **WHEN** an operator installs the Developer profile
- **THEN** all four mandatory Developer Ecosystem components SHALL be installed or configured through their supported native mechanisms

### Requirement: Least-privilege execution

MCP Lab Core SHALL NOT expose unrestricted shell, root access or unrestricted Docker socket access by default.

#### Scenario: Unauthorized mutation
- **WHEN** a client invokes a mutating capability without its required authorization or confirmation
- **THEN** MCP Lab SHALL reject the operation and record the denial

### Requirement: Evidence-based completion

MCP Lab's supported task-completion workflow SHALL require actual acceptance evidence before it marks a Beads task complete.

#### Scenario: Missing test evidence
- **WHEN** an agent attempts to complete a task without required passing test and commit evidence
- **THEN** MCP Lab SHALL refuse completion and identify the missing evidence

### Requirement: Beads is the sole task authority

MCP Lab SHALL use native Beads for project tasks, dependencies, blockers, readiness and claims.

#### Scenario: Ready task discovery
- **WHEN** an agent asks for ready work
- **THEN** MCP Lab SHALL return the native Beads result and SHALL NOT consult a competing task database

### Requirement: OpenSpec is the sole specification authority

MCP Lab SHALL use native OpenSpec for change proposals, requirements, design, plans, validation and archival.

#### Scenario: Change validation
- **WHEN** a change is prepared for implementation or archival
- **THEN** the native OpenSpec validator SHALL run and its actual result SHALL be retained as evidence

### Requirement: Codebase Memory is the sole code intelligence authority

MCP Lab SHALL use native Codebase Memory indexing and graph/query capabilities.

#### Scenario: Stale index
- **WHEN** the indexed Git revision differs from the current clean committed revision
- **THEN** MCP Lab SHALL report the index as stale and SHALL NOT present it as current

### Requirement: Superpowers remains agent-side

MCP Lab SHALL install and discover Superpowers through supported agent-native plugin/skills mechanisms.

#### Scenario: Agent plugin discovery
- **WHEN** a supported agent is configured for the Developer profile
- **THEN** MCP Lab SHALL report whether the upstream Superpowers skills are discoverable without running a background Superpowers service

### Requirement: Independent component lifecycle

MCP Lab SHALL pin and manage each mandatory upstream component independently.

#### Scenario: Single component update
- **WHEN** an operator updates one Developer Ecosystem component
- **THEN** unrelated component versions SHALL remain unchanged unless an explicit compatibility constraint requires otherwise
