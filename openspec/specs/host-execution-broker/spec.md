# host-execution-broker Specification

## Purpose
The Host Execution Broker is the separate, bounded execution service between
the hardened MCP Lab Core and isolated Docker Workers: a local Unix Domain
Socket API that authorizes every request, confines execution to the execution
root and allowlisted images, enforces resource limits, audits every operation,
cancels live workers and recovers in-flight work after a crash, so the Core
delegates execution without ever holding the Docker socket.

## Requirements

### Requirement: Host Execution Broker service

MCP Lab SHALL provide a separate Host Execution Broker service that runs as
its own non-root process, listens on a local Unix Domain Socket, and is the
single execution path for Docker-backed workers; the hardened Core SHALL
reach it only through that socket and SHALL NOT hold the Docker socket,
arbitrary host filesystem access, or arbitrary shell execution.

#### Scenario: The Core delegates execution to the broker

- **WHEN** a Docker-backed workflow step needs to run
- **THEN** the Core sends a typed request over the Unix Domain Socket and the
  broker performs the execution
- **AND** the Core's own configuration mounts no Docker socket

#### Scenario: The broker refuses an unauthorized peer

- **WHEN** a client connects that the socket permissions or the broker's peer
  identity policy do not allow
- **THEN** the broker refuses the request and records the refusal in the audit
  trail

### Requirement: Broker typed API and authorization

The broker SHALL expose a minimal typed API (`worker.start`, `worker.status`,
`worker.cancel`, `worker.result`, `health`) over the socket and SHALL
authorize every request before acting: a registered workspace, an allowlisted
worker image, an argv with no shell interpretation, paths confined to the
execution root with no traversal or symlink escape, and limits within
configured bounds. `worker.start` SHALL be idempotent per request key.

#### Scenario: A request outside policy is refused

- **WHEN** a request names an unregistered workspace, a non-allowlisted image,
  a path outside the execution root, or out-of-bounds limits
- **THEN** the broker refuses it with a typed error and writes nothing

#### Scenario: A duplicate start does not launch twice

- **WHEN** `worker.start` is sent twice with the same idempotency key
- **THEN** the broker returns the existing worker instead of launching a
  second container

### Requirement: Isolated per-task Docker workers

Each brokered worker SHALL run as one container created for one task, with a
scoped read-only base checkout and a disposable work area, no network access,
bounded CPU, memory, process and output limits, and SHALL be destroyed after
completion, returning a bounded verifiable result. No privileged container
SHALL be created.

#### Scenario: A worker runs isolated and is destroyed

- **WHEN** a worker completes, fails, or is cancelled
- **THEN** its container is removed and the task's result is returned bounded
- **AND** the worker had no network access and ran under its resource limits

### Requirement: Broker cancellation and crash recovery

The broker SHALL support cancelling a live worker by terminating its process
group and removing its container, and SHALL recover after an abnormal
termination by reconciling its persisted in-flight intents and removing
orphaned containers, without replaying destructive work on its own.

#### Scenario: Cancelling a live worker stops it

- **WHEN** `worker.cancel` targets a running worker
- **THEN** the broker terminates the worker and removes its container, and the
  attempt surfaces as interrupted rather than recording a result

#### Scenario: The broker recovers after a crash

- **WHEN** the broker restarts after an abnormal termination
- **THEN** it reconciles its persisted intents, removes orphaned containers,
  and leaves the work for the Core's run recovery to re-drive

### Requirement: Broker audit

The broker SHALL record an audit entry for every operation (timestamp, peer
identity, operation, request digest, workspace, image, outcome, duration) and
SHALL fail closed: a state-changing operation that cannot be audited is
refused rather than performed.

#### Scenario: Every operation is audited

- **WHEN** the broker handles any request
- **THEN** an audit entry is written, and a state-changing operation that
  cannot be audited is refused
