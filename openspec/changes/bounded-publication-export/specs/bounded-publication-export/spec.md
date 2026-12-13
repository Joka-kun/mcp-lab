## ADDED Requirements

### Requirement: Bounded reviewed export transport
The system SHALL support an optional deterministic byte-paged representation of the existing verified publication export, with a whole-payload SHA-256.

#### Scenario: Continuation
- **WHEN** a caller requests a continuation with the same current authorization and expected payload digest
- **THEN** the system returns at most 8192 decoded bytes and the next offset or end marker

#### Scenario: Payload changes
- **WHEN** the current payload digest differs from the expected digest
- **THEN** the system refuses continuation and requires a fresh export

#### Scenario: Compatibility and access
- **WHEN** no page offset is supplied
- **THEN** the system returns the existing full export
- **AND** all existing authorization, review and exact-tree checks apply in either mode
