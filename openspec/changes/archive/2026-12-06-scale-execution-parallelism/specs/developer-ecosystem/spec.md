# Delta: developer-ecosystem

## ADDED Requirements

### Requirement: Build and execution diagnostics

MCP Lab SHALL let an operator identify the running build and the current execution load: the build Git SHA, the state schema version, the MCP interface version, and separate counts of queued runs, running runs and active worker capacity. Connected MCP clients SHALL be accounted independently of Docker containers.

#### Scenario: The operator inspects the build identity

- **WHEN** the operator runs the diagnostic command
- **THEN** MCP Lab reports the checkout Git SHA (or an explicit unknown marker), the SQLite schema version and the MCP interface version
- **AND** the lightweight MCP status snapshot resolves no subprocess for these fields

#### Scenario: The operator inspects execution load

- **WHEN** a status request includes execution accounting
- **THEN** MCP Lab reports the queued run count, the running run count and the detected concurrent worker capacity as separate fields
- **AND** the counts come from the shared execution state without reading run artifacts

#### Scenario: Many clients share one system

- **WHEN** sixteen independent MCP client sessions connect to the same state directory
- **THEN** each session initializes and lists tools independently
- **AND** the sessions occupy no worker slots until they start runs