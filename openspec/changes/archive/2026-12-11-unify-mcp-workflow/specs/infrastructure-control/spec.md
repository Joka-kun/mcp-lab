## ADDED Requirements

### Requirement: Bounded Linux module observation
The Linux provider SHALL support an explicitly granted read-only kernel module inventory using a fixed command without caller arguments.

#### Scenario: Granted Linux module inventory
- **WHEN** an authorized operator runs the named observation for a Linux target
- **THEN** the result returns bounded module names, sizes and reference counts and issues no module changes.
