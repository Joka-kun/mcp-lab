## ADDED Requirements

### Requirement: Bounded CPU backfill for waiting runs

The coordinator SHALL use a configurable limit on additional starts ahead of
one waiting CPU-blocked run, when the request otherwise fits the observed
admission budgets and can plausibly fit after the coordinator's own active
CPU allocations are released. The default setting of zero SHALL leave backfill
unlimited; only an explicit positive setting SHALL bound backfill. The
coordinator SHALL NOT preempt workers, alter the approved budgets, or
bypass Broker admission.

#### Scenario: An otherwise runnable CPU-wide job is repeatedly bypassed

- **WHEN** this coordinator's active jobs fragment the available CPU and the backfill limit for a waiting run is reached
- **THEN** the coordinator stops replenishing slots until the waiting run can be admitted or is no longer an eligible priority candidate
- **AND** already-running jobs finish under their existing limits

#### Scenario: The priority candidate is no longer eligible

- **WHEN** the candidate leaves the ready queue or no longer fits the recoverable CPU or other observed resources
- **THEN** the coordinator releases its protected priority and continues admitting fitting work
- **AND** no run is failed or persisted by this fairness policy
