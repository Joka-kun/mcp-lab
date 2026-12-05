## ADDED Requirements

### Requirement: Release archive expansion is bounded

MCP Lab MUST enforce a maximum total declared uncompressed payload size while scanning every member of a downloaded release archive. The limit MUST apply to all members, not only the executable selected for extraction, and MUST be checked before accepting the archive.

#### Scenario: Archive exceeds the expansion budget

- **WHEN** the sum of declared member sizes exceeds the installer expansion limit
- **THEN** MCP Lab rejects the archive before extracting or publishing an executable
- **AND** temporary staging files are removed

#### Scenario: Unselected archive members contribute to the limit

- **WHEN** large documentation, data or other non-executable members push the archive over the expansion limit
- **THEN** MCP Lab rejects the archive even though those members would not be extracted

#### Scenario: Archive remains within bounds

- **WHEN** every member is valid and the total declared payload size remains within the limit
- **THEN** MCP Lab continues to enforce the existing path, member-count, executable-size and SHA-256 checks
