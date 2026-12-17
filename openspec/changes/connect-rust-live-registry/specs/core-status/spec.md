## ADDED Requirements

### Requirement: Native live observation

An explicitly selected Rust observer SHALL restrict its tools to lab_status, workspace_list and project_list. It SHALL read the existing registry under its maintenance barrier and query only Broker health. It SHALL NOT create, migrate or mutate state, accept paths from callers or dispatch to Python.

#### Scenario: Active registry and Broker

- **WHEN** an operator selects live observation with a valid registry and socket
- **THEN** the observer returns current inventory and consistent counts with sanitized Broker capacity

#### Scenario: Maintenance or restore

- **WHEN** the registry is locked exclusively, marked for restore or unsafe to read
- **THEN** the observer refuses inventory reads and reports unavailable state without repairing the registry

#### Scenario: Broker unavailable

- **WHEN** Broker health cannot be authenticated or read
- **THEN** status reports unknown Broker capacity and existing registry reads remain usable

#### Scenario: Profile or path supplied by client

- **WHEN** the caller attempts to select a profile, path or mutation
- **THEN** the observer rejects that call before state access
