## ADDED Requirements

### Requirement: Scope live context
The server SHALL return the same bounded context sections for every harness and access profile, subject to permissions.

#### Scenario: Dependency unavailable
- **WHEN** a registered workspace has an unavailable dependency
- **THEN** the response marks its section unavailable and retains other results

#### Scenario: Restricted connection
- **WHEN** a restricted client requests context
- **THEN** the response retains all section keys and marks restricted sections unavailable with an access_restricted reason
