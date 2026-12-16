## ADDED Requirements

### Requirement: Explicit rebase of an unpublished Beads candidate

MCP Lab SHALL allow the current owner on the full-access connection to requeue an exact saved candidate on an explicitly identified newer workspace revision without creating another task or run.

#### Scenario: An unchanged candidate is replayed

- **WHEN** the current owner supplies the recorded base, observed descendant HEAD, saved checkpoint revision and exact candidate digest of an unpublished failed or verified run
- **AND** all candidate paths still have their original source entries and the candidate changes the descendant tree
- **THEN** MCP Lab SHALL retain the previous attempts and their bases and queue the same candidate on the descendant
- **AND** a new verification and review are required before the new tree may enter delivery

#### Scenario: The exact candidate cannot be replayed safely

- **WHEN** the lease, base, checkpoint or candidate no longer matches, the revision is unrelated, the paths overlap, or the candidate is already present
- **THEN** MCP Lab SHALL refuse without admitting a new verification or updating the run
- **AND** a cancelled, exhausted, completed or publishing run SHALL NOT be reactivated

#### Scenario: A queued rebase is delayed

- **WHEN** a queued rebase is refused temporarily by the worker broker
- **THEN** it SHALL retain the exact candidate and new base without consuming an attempt
- **AND** if workspace HEAD changes, MCP Lab SHALL NOT report the proposal as verified on the current revision
