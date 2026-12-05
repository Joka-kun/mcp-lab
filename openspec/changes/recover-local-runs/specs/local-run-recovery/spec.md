## ADDED Requirements

### Requirement: Durable local run recovery

MCP Lab SHALL persist execution transitions atomically and accept a result only for the current attempt.

#### Scenario: An interrupted attempt is recovered

- **WHEN** a queued attempt loses its local coordinator process
- **THEN** a restarted worker can recover the run and record a new attempt without changing the source checkout

### Requirement: Offline Docker execution

MCP Lab SHALL support executing workflow commands in a dedicated container with scoped inputs and resource limits.

#### Scenario: Docker is selected

- **WHEN** a configured workflow command executes
- **THEN** it receives only its isolated checkout and staged inputs and runs without network or coordinator state mounts
