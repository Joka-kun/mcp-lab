# Delta: local-run-recovery

## MODIFIED Requirements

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