# Local Run Recovery Specification

## Purpose

Defines durable local workflow execution so queued runs survive restarts, preserve committed inputs and verification evidence, and recover within bounded offline worker slots.

## Requirements

### Requirement: Durable local run recovery

MCP Lab SHALL persist execution transitions atomically and accept a result only for the current attempt.

#### Scenario: An interrupted attempt is recovered

- **WHEN** a queued attempt loses its local coordinator process
- **THEN** a restarted worker can recover the run and record a new attempt without changing the source checkout
- **AND** abandoned temporary copies are cleaned up while run evidence is retained

#### Scenario: An attempted input replacement is interrupted before commit

- **WHEN** a process stops after staging a replacement patch but before committing its attempt in SQLite
- **THEN** recovery uses the input of the last committed attempt
- **AND** a patch is visible as verified only after the current attempt's verification receipt commits

#### Scenario: A client retries a queued submission

- **WHEN** a queued submission provides the same request key and inputs in the same workspace
- **THEN** it returns the existing run and its status
- **AND** a submission with different inputs under that key is rejected

#### Scenario: Submission stops before or after queue commit

- **WHEN** a process stops during submission and an operator creates a backup
- **THEN** MCP Lab removes marked submission staging that has no committed run
- **AND** it preserves committed inputs and legacy run records

#### Scenario: Review stops before storing its verdict

- **WHEN** a process stops after preparing a review checkout
- **THEN** backup and review retry discard that temporary checkout
- **AND** review logs and any committed receipts remain available

#### Scenario: Another local queue worker is active

- **WHEN** a second queue worker starts with the same state directory
- **THEN** it reports that the first worker already owns the queue before scanning pending runs

#### Scenario: Multiple clients submit the same Beads task

- **WHEN** clients submit the same task ID with matching inputs in one workspace
- **THEN** they receive the same run
- **AND** the task ID and any OpenSpec reference remain visible in workflow receipts and newly created draft PRs

#### Scenario: An operator inspects an existing Beads task

- **WHEN** an operator selects a registered workspace and the exact ID of a task in its Beads store
- **THEN** the CLI reads the task and reports the associated SQLite run if it exists

#### Scenario: An operator submits an existing Beads task

- **WHEN** an operator requests a new queued run using the content of an existing Beads task
- **THEN** the CLI uses the title and description only if Beads reports that exact task as ready
- **AND** a repeated submission uses the original run and the existing submission checks

#### Scenario: An operator selects the next ready Beads task

- **WHEN** an operator requests the next Beads task for one workspace
- **THEN** MCP Lab selects the highest-priority ready task without an existing run and queues one run
- **AND** equal priorities are ordered by task ID and an exhausted ready list reports idle

#### Scenario: Beads readiness changes before execution

- **WHEN** a queued run was admitted from Beads and its task becomes blocked before an attempt starts
- **THEN** it remains queued without consuming an attempt
- **AND** the worker reports a retry time and can start the run once Beads reports it ready again

#### Scenario: A configured worker has no runnable local work

- **WHEN** a worker configured for Beads intake finds no runnable task in SQLite
- **THEN** it can take the next ready Beads task and process that queued run
- **AND** an empty or failed intake is retried with a delay while queued local work retains priority

#### Scenario: An operator cancels waiting work

- **WHEN** an operator cancels a waiting run before a worker claims it
- **THEN** the worker skips it and preserves its history

#### Scenario: An operator retries a failed Docker run

- **WHEN** an operator retries a failed Docker run with saved inputs and attempts remaining
- **THEN** the worker can take a new attempt on the same recorded Git base

### Requirement: Offline Docker execution

MCP Lab SHALL support executing workflow commands in a dedicated container
with scoped inputs and resource limits. For a Docker-backed worker, the
execution SHALL be delegated to the Host Execution Broker over its Unix
Domain Socket rather than launched directly against the Docker socket from
the coordinator, so the hardened Core never holds the Docker socket.

#### Scenario: Docker is selected

- **WHEN** a configured workflow command executes
- **THEN** it receives only its isolated checkout and staged inputs and runs
  without network or coordinator state mounts
- **AND** the coordinator delegates the execution to the Host Execution
  Broker instead of launching the container itself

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

### Requirement: Verified Beads outcome

MCP Lab SHALL allow a verified run and its approved exact-tree review to close the originating Beads task through an explicit operator command.

#### Scenario: The Beads update succeeds but the receipt is interrupted

- **WHEN** the operator retries the same outcome
- **THEN** MCP Lab SHALL find the exact task already closed with the same run and tree receipt
- **AND** SHALL record that outcome without closing another task or producing a duplicate

### Requirement: Managed local Beads recovery

MCP Lab SHALL capture a selected registered workspace's Beads backup and the execution state under one maintenance window after the operator stops independent Beads writers.

#### Scenario: An operator creates and restores a managed snapshot

- **WHEN** the operator selects a workspace and its configured private local backup directory
- **THEN** MCP Lab syncs the selected Beads store under the maintenance lock and includes its checked files in the bundle
- **AND** an explicitly confirmed Beads restore verifies the bundle and matches the original workspace

### Requirement: Resource admission control

The coordinator SHALL verify available resources before starting each run, distinguish unknown resources from exhausted resources, reserve headroom for MCP Lab and other host processes, account for running and starting runs exactly once against the resources the fresh report cannot yet reflect, admit runs that fit even when a larger run ahead of them does not, and keep runs queued while capacity is exhausted without failing or losing them.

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

- **WHEN** a queued run was submitted with individual CPU, memory or timeout requirements
- **THEN** admission control compares the run's declared budgets against the available resources minus the reservations of running and starting runs
- **AND** the worker container is launched with those requirements

#### Scenario: A large run does not block the queue

- **WHEN** a large run at the head of the queue does not fit while smaller ready runs do
- **THEN** the coordinator dispatches the smaller runs and retries the large run on subsequent cycles
- **AND** a repeatedly skipped large run regains priority so it is not starved by a stream of small runs

#### Scenario: Consumption is counted once

- **WHEN** a started run's container resource usage becomes visible in the fresh resource report
- **THEN** the coordinator stops subtracting that run's reservation from memory and disk instead of subtracting it twice
- **AND** the reservation still covers the window between dispatch and the report reflecting the container

#### Scenario: CPU accounting is unified

- **WHEN** the coordinator measures CPU capacity
- **THEN** it combines the cgroup CPU quota, CPU affinity and cpuset into one effective count and resolves cgroup limits through the coordinator's real group path
- **AND** a container coordinator is bounded by its own cgroup headroom and by Docker-host availability together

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
