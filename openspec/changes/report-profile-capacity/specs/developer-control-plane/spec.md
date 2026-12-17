## ADDED Requirements

### Requirement: Advisory profile capacity

For a registered workspace, MCP Lab SHALL provide a read-only queue view
comparing standard Worker and approved profile resource ceilings without
disclosing Worker configuration or reserving capacity.

#### Scenario: Different requests share the same sampled resources

- **WHEN** a client requests `dev_queue(workspace_id=..., view="capacity")`
- **THEN** each slot estimate SHALL independently reflect the same host and Broker sample, using operator-approved budgets
- **AND** default profile selection and all existing queue responses SHALL remain unchanged

#### Scenario: Missing evidence and known exhaustion

- **WHEN** a host dimension is unknown or current Broker health is incomplete or unavailable
- **THEN** an unproven positive estimate SHALL be null, never a cached or standard slot count
- **AND** known exhaustion SHALL remain zero
