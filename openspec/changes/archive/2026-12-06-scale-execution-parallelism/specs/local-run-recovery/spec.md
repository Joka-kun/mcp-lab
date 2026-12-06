# Delta: local-run-recovery

## MODIFIED Requirements

### Requirement: Bounded local concurrency

The coordinator SHALL support operator-configurable parallel verification with any positive slot count up to a generous sanity bound, an automatic resource-derived default, at most one attempt per run at a time, dynamic refill of freed slots, and graceful shutdown.

#### Scenario: Two independent runs are queued

- **WHEN** a coordinator with two slots processes two distinct Docker runs
- **THEN** it MAY verify them concurrently while protecting each run with its existing lock
- **AND** a replacement coordinator can recover running attempts after process loss

#### Scenario: The operator selects an arbitrary slot count

- **WHEN** the coordinator starts with an explicit slot count between one and the sanity bound
- **THEN** it verifies up to that many distinct runs concurrently through one dispatch path
- **AND** an out-of-range or non-integer slot count is rejected with a typed error before any run starts

#### Scenario: Automatic mode derives the slot count

- **WHEN** the coordinator starts in automatic mode
- **THEN** it derives the slot count from the detected CPU, memory and disk capacity divided by the per-run execution budget, clamped to at least one slot
- **AND** unreadable resource sources degrade conservatively to one slot

#### Scenario: The ready queue exceeds the local slot count

- **WHEN** a scan finds more ready runs than available local slots
- **THEN** the coordinator submits only as many jobs as there are slots and refills each freed slot from the queue
- **AND** one slow run does not delay a new run starting in an otherwise free slot

#### Scenario: The coordinator receives a shutdown signal

- **WHEN** the coordinator receives SIGINT or SIGTERM
- **THEN** it dispatches no further runs, lets in-flight runs finish, releases the worker lock and exits with a status reflecting observed failures

#### Scenario: The ready scan is paged

- **WHEN** a worker scans a large queue
- **THEN** it reads ready IDs in row order through bounded pages and releases SQLite before running a job
- **AND** newly inserted runs beyond the scan boundary wait for the next scan

## ADDED Requirements

### Requirement: Resource admission control

The coordinator SHALL verify available resources before starting each run and SHALL keep runs queued while capacity is exhausted, without failing or losing them.

#### Scenario: Capacity is exhausted while runs are queued

- **WHEN** the detected capacity cannot fit one more run and ready runs remain queued
- **THEN** the coordinator dispatches nothing new and the runs stay in the queued state
- **AND** the queued runs start when capacity becomes available again

#### Scenario: Resources shrink while the coordinator runs

- **WHEN** the host or cgroup memory limit drops while runs are executing
- **THEN** freed slots are not refilled beyond the newly detected capacity
- **AND** no running attempt is killed or restarted because of the change