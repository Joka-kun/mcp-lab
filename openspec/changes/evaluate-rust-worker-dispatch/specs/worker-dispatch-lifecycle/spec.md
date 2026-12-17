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

### Requirement: Check reservations require final evidence

The experimental supervisor SHALL keep an authorized check reserved across uncertain
replies and cancellation acknowledgments until an authoritative outcome for the
same attempt is committed. A rejected or superseded reply SHALL NOT discharge work.

#### Scenario: An accepted start loses its reply

- **WHEN** a caller loses the response to a check launch
- **THEN** the next action queries status by the original check key, not another launch
- **AND** subsequent operations use only the worker ID once known

#### Scenario: Cancellation races an in-flight launch

- **WHEN** cancellation is acknowledged before the launcher has exited
- **THEN** the supervisor retains the reservation during result collection
- **AND** the outstanding start ticket cannot replace the cancellation

#### Scenario: A journal cannot accept the outcome

- **WHEN** a final outcome is available but the attempt commit fails
- **THEN** a retry can commit the same outcome without dispatching the check again
- **AND** only a successful commit permits drain to finish

#### Scenario: Admission and execution differ

- **WHEN** the Broker reports a temporary admission shortage
- **THEN** the caller receives a deferred outcome distinct from a hard refusal, a failed launch and a completed check
