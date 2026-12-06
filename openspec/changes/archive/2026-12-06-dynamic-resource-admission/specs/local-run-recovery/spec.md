# Delta: local-run-recovery

## MODIFIED Requirements

### Requirement: Bounded local concurrency

The coordinator SHALL support dynamic parallel verification bounded only by the operator's desired maximum and the detected resources: one execution thread per actively running task, none for queued tasks, no fixed capacity constant in source, automatic resource-derived concurrency that grows and shrinks without restarting the coordinator, at most one attempt per run at a time, and graceful shutdown.

#### Scenario: Two independent runs are queued

- **WHEN** a coordinator with two slots processes two distinct Docker runs
- **THEN** it MAY verify them concurrently while protecting each run with its existing lock
- **AND** a replacement coordinator can recover running attempts after process loss

#### Scenario: The operator selects an arbitrary slot count

- **WHEN** the coordinator starts with an explicit positive slot count
- **THEN** that count is the desired maximum, still bounded by the detected resource capacity
- **AND** a non-integer or non-positive slot count is rejected with a typed error before any run starts

#### Scenario: Automatic mode derives the slot count

- **WHEN** the coordinator starts in automatic mode
- **THEN** it derives the concurrency from the available CPU, memory and disk resources divided by the per-run execution budget, recomputed every dispatch cycle
- **AND** the concurrency grows when resources free up and shrinks when they are consumed, without restarting the coordinator

#### Scenario: The ready queue exceeds the local slot count

- **WHEN** a scan finds more ready runs than the resources admit
- **THEN** the coordinator dispatches only as many runs as fit and refills each freed slot from the queue
- **AND** queued runs consume no execution threads while they wait

#### Scenario: The coordinator receives a shutdown signal

- **WHEN** the coordinator receives SIGINT or SIGTERM
- **THEN** it dispatches no further runs, lets in-flight runs finish, releases the worker lock and exits with a status reflecting observed failures

#### Scenario: The ready scan is paged

- **WHEN** a worker scans a large queue
- **THEN** it reads ready IDs in row order through bounded pages and releases SQLite before running a job
- **AND** newly inserted runs beyond the scan boundary wait for the next scan

### Requirement: Resource admission control

The coordinator SHALL verify available resources before starting each run, SHALL distinguish unknown resources from exhausted resources, SHALL reserve headroom for MCP Lab and other host processes, SHALL account for the budgets of running and starting runs exactly once, and SHALL keep runs queued while capacity is exhausted without failing or losing them.

#### Scenario: Capacity is exhausted while runs are queued

- **WHEN** the available resources cannot fit one more run and ready runs remain queued
- **THEN** the coordinator dispatches nothing new, admitting zero runs when resources are exhausted
- **AND** the queued runs start when capacity becomes available again

#### Scenario: Resources shrink while the coordinator runs

- **WHEN** the host or cgroup memory limit drops while runs are executing
- **THEN** freed slots are not refilled beyond the newly available resources minus the running tasks' reserved budgets
- **AND** no running attempt is killed or restarted because of the change

#### Scenario: Resource state is unknown

- **WHEN** the memory or disk sources cannot be read
- **THEN** the coordinator degrades conservatively to admitting one run at a time instead of guessing a large capacity
- **AND** the diagnostics report the unknown state rather than hiding it

#### Scenario: A run declares an individual resource budget

- **WHEN** a queued run was submitted with a memory requirement
- **THEN** admission control compares the run's declared budget against the available resources minus the reservations of running and starting runs
- **AND** the worker container is launched with that requirement