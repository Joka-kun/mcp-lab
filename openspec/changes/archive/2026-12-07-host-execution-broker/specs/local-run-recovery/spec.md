# Delta: local-run-recovery

## MODIFIED Requirements

### Requirement: Offline Docker execution

MCP Lab SHALL support executing workflow commands in a dedicated container
with scoped inputs and resource limits. For a Docker-backed worker, the
execution SHALL be delegated to the Host Execution Broker over its Unix
Domain Socket rather than launched directly against the Docker socket from
the coordinator, so the hardened Core never holds the Docker socket.

#### Scenario: Docker is selected

- **WHEN** a configured workflow command executes
- **THEN** it receives only its isolated checkout and staged inputs and runs
  without network or coordinator state mounts
- **AND** the coordinator delegates the execution to the Host Execution
  Broker instead of launching the container itself