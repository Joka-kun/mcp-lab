## ADDED Requirements

### Requirement: Private Rust native task owner

The experimental owner SHALL keep task data in a single native store per registered workspace, validate the role and session before mutations and coordinate every access with maintenance.

#### Scenario: An agent creates and edits an ordinary task

- **WHEN** a full connection submits a validated creation or edit
- **THEN** Rust uses the pinned native CLI, validates the exact task after writing and rejects stale text, ownership or conflicting retry data

#### Scenario: An agent targets unavailable or competing state

- **WHEN** a call targets unregistered, unsafe, ambiguous, locked or incomplete state
- **THEN** it fails without a JSON fallback, a competing store or a claimed success

#### Scenario: Completion requires a run

- **WHEN** a task is run-bound or has an assigned active claim
- **THEN** manual completion is denied
