## ADDED Requirements

### Requirement: Operator updates
The system SHALL offer owner-only MCP operations for GitHub default branch and committed local HEAD with durable outcomes.

#### Scenario: Confirmed revision
- **WHEN** an owner confirms an unchanged preview
- **THEN** a host process continues independently and records the result for reconnection

#### Scenario: Stale or unauthorized request
- **WHEN** the revision or baseline changes or consent is absent
- **THEN** the system rejects the request before changing any live service

#### Scenario: Revert software
- **WHEN** the owner confirms the previous known image
- **THEN** the host uses the same guarded upgrade procedure on that image
