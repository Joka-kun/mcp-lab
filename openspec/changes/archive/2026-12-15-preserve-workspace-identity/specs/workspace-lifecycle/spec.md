## ADDED Requirements

### Requirement: Preserve workspace identity on relocation
MCP Lab SHALL preserve workspace and linked project IDs when moving a Git checkout or reconnecting a missing registered path to a verified catalog checkout.

#### Scenario: An attached workspace moves
- **WHEN** a confirmed move succeeds
- **THEN** the same workspace and project IDs resolve to the new path and existing history remains linked

#### Scenario: Repair a missing path
- **WHEN** an authorized operator confirms an unchanged preview of an available replacement using the full workspace ID
- **THEN** only the registered path changes and no source file is modified

#### Scenario: Unsafe or stale replacement
- **WHEN** the candidate is outside the catalog, linked, already registered, has conflicting history, has changed since preview or a workflow is active
- **THEN** the registration is unchanged

#### Scenario: Insufficient evidence
- **WHEN** no prior commit or bound remote can be checked
- **THEN** repair requires an explicit acknowledgement of missing identity evidence
