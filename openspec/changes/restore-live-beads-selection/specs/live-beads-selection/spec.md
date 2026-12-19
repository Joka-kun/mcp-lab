## ADDED Requirements

### Requirement: Registered native store selection
The live task adapter SHALL select an existing registered workspace store under the maintenance and workspace gates and reject competing stores.

#### Scenario: Existing workspace store
- **WHEN** the registered workspace has a valid local store and no external store
- **THEN** the adapter selects the local store without provisioning another

#### Scenario: Competing stores
- **WHEN** both stores exist
- **THEN** the adapter refuses the request before running Beads
