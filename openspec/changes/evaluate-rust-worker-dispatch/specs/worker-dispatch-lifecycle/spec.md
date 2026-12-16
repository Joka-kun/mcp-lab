## ADDED Requirements

### Requirement: Experimental dispatcher drains admitted work on stop

The experimental worker lifecycle SHALL bound concurrent reservations by a caller-provided positive slot limit. A stop request SHALL reject all new reservations and SHALL NOT discard in-flight work.

#### Scenario: Stop with free slots while work is in flight
- **WHEN** a caller requests stop while reservations remain and at least one slot is free
- **THEN** the supervisor enters Draining, refuses new reservations and continues to accept matching completions
- **AND** it reports Stopped only after the last in-flight reservation is completed

#### Scenario: Stop with no work in flight
- **WHEN** an idle supervisor receives a stop request
- **THEN** it enters Stopped immediately, and repeated stop requests do not change its result

### Requirement: Completion affects only its own dispatch reservation

The experimental worker lifecycle SHALL release a reservation exactly once for a matching completion. A stale completion SHALL NOT affect a new reservation of the same run ID or change the exit status.

#### Scenario: A completion is repeated after the run is reserved again
- **WHEN** a run has completed and been reserved again, and the original reservation reports another completion
- **THEN** the current reservation remains in flight and the repeated completion is rejected

#### Scenario: An admitted dispatch finishes with failure
- **WHEN** the supervisor accepts a failed completion before or during shutdown and later drains
- **THEN** its exit outcome reports failure even if subsequent completions succeed
