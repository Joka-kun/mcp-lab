## ADDED Requirements

### Requirement: Inspect registered workspace metadata without mutation
The system SHALL report advisory Beads and OpenSpec access status for a registered workspace without reading artifact contents, invoking native CLIs, provisioning stores or broadening permissions.

#### Scenario: Metadata is absent
- **WHEN** a registered workspace has no native metadata
- **THEN** the status reports missing metadata without creating it

#### Scenario: Source catalog is read-only
- **WHEN** embedded Dolt data and gates have scoped writable access but the surrounding source is read-only
- **THEN** the Beads preflight considers those scoped paths independently
- **AND** OpenSpec read access is distinguished from mutation readiness

#### Scenario: Conflicting stores exist
- **WHEN** both local and external Beads stores are present
- **THEN** the system reports a conflict without migrating or selecting a different authority

#### Scenario: Unsafe or inaccessible entry
- **WHEN** a metadata path is a symlink or cannot be accessed
- **THEN** the system reports the access problem without following the link or changing permissions
