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

### Requirement: Mandatory hardened execution mode

MCP Lab MUST resolve container execution through one unambiguous mode
configuration and MUST NOT transition implicitly between modes. Broker
execution MUST be the default and the mode selected by the deployment
template; a missing broker socket or an unavailable broker MUST produce an
explicit failure. Direct Docker execution MUST require the explicitly
selected local development mode.

#### Scenario: Hardened deployment without a broker

- **WHEN** the Core runs in broker mode and the broker socket is missing or unreachable
- **THEN** the execution attempt fails with an explicit error
- **AND** no direct Docker execution is performed as a fallback

#### Scenario: Local development mode

- **WHEN** an operator explicitly selects the direct execution mode
- **THEN** container workers run through the local Docker backend
- **AND** hardened deployments never reach that path

### Requirement: Independent aggregate resource admission

The broker MUST enforce aggregate resource budgets independently of the
coordinator: concurrent worker count, total CPU, total memory and total PIDs.
Reservations MUST be atomic under concurrent requests, MUST be released
exactly once on completion, launch failure, cancellation and timeout, and
MUST be reconciled as orphaned after a broker restart. An over-budget request
MUST be refused without leaving intent or reservation state behind.

#### Scenario: Unbounded coordinator

- **WHEN** more workers are requested than the broker aggregate budgets allow
- **THEN** the broker refuses the excess requests with a typed admission error
- **AND** the coordinator's own admission state is irrelevant to the refusal

#### Scenario: Parallel requests racing for the budget

- **WHEN** parallel worker requests arrive while the aggregate budget is exhausted
- **THEN** exactly the budget-sized subset is admitted
- **AND** the remaining requests are refused without partial state

#### Scenario: Broker crash with held reservations

- **WHEN** the broker is killed while reservations are held
- **THEN** a restarted broker removes orphaned containers, marks the intents interrupted and clears every persisted reservation

### Requirement: Worker checkout provenance binding

The broker MUST verify that every worker checkout belongs to the registered
workspace: it MUST be shaped exactly like the coordinator's depth-1 staging
fetch — a standalone shallow Git repository without configured remotes and
without a foreign object store — and its recorded `.git/FETCH_HEAD` source
MUST reference the registered workspace root. The supplied workspace ID
MUST NOT alone be treated as sufficient proof.

#### Scenario: Foreign checkout substitution

- **WHEN** a worker request presents a checkout staged from another repository under a permitted workspace ID
- **THEN** the broker refuses the request with a binding error
- **AND** no container is launched

#### Scenario: Borrowed object store

- **WHEN** a checkout resolves Git objects through a foreign store such as alternates
- **THEN** the broker refuses the request with a binding error
- **AND** no container is launched

### Requirement: Fetch commit and object-store consistency

The worker checkout's recorded fetch commit MUST equal its HEAD, and the
HEAD commit MUST exist in both the checkout's own object store and the
registered workspace object store.

#### Scenario: Forged Git provenance

- **WHEN** a checkout carries a recorded fetch commit different from HEAD or a HEAD object missing from either store
- **THEN** the broker refuses the request with a binding error
- **AND** no container is launched

### Requirement: Staged-only differences from HEAD

Every difference between the worker checkout and its HEAD MUST be a staged
index change: the legitimate candidate is applied with `git apply --index`,
so unstaged worktree modifications and untracked files mark hand-forged
content and MUST be refused with a typed error.

#### Scenario: Forged worktree content

- **WHEN** a checkout under an authentic HEAD carries unstaged modifications or untracked files
- **THEN** the broker refuses the request with a binding error
- **AND** no container is launched

#### Scenario: Correctly staged checkout

- **WHEN** the checkout was staged from the registered workspace root with the candidate applied to the index
- **THEN** the binding check passes and execution proceeds under the normal admission path

### Requirement: Per-attempt verified tree authorization

Every worker start MUST declare the full SHA of the Git tree verified for
that execution attempt (`expected_tree`), and the broker MUST refuse any
request without a well-formed declaration. The worker checkout's tree and
the tree of the broker-owned staging copy MUST equal the declared tree, so
the worker only ever executes the content authorized for the specific
workspace and attempt. The declaration is part of the audited request
digest.

#### Scenario: Missing or malformed declaration

- **WHEN** a worker start request omits `expected_tree` or carries a malformed value
- **THEN** the broker refuses the request with a typed error
- **AND** no container is launched

#### Scenario: Content differs from the authorized tree

- **WHEN** the checkout or the staged copy does not match the declared verified tree
- **THEN** the broker refuses the request with a binding error
- **AND** no container is launched

### Requirement: Broker-private staging of worker sources

Before the Docker bind mount the broker MUST copy the verified checkout
into broker-private storage, and the copy's pinned Git state (HEAD commit,
tree and working-tree status, covering tracked modifications, index changes
and untracked files) MUST equal the original checkout read at staging time.

#### Scenario: Content substituted during staging

- **WHEN** the staged copy and the original checkout disagree at staging time
- **THEN** the broker refuses the attempt with a typed binding error
- **AND** no container is launched

### Requirement: Frozen worker source mount

The worker MUST mount the frozen broker-private copy and never the
coordinator-owned staging directory, so a mutation after staging cannot
reach the worker filesystem.

#### Scenario: Original mutated after staging

- **WHEN** the coordinator-owned staging directory is mutated after the copy was verified
- **THEN** the worker still executes the frozen verified copy
- **AND** the mutation never reaches the worker filesystem

### Requirement: Docker-only rootless Broker deployment

Core and the Broker MUST run as Compose services from one immutable image revision, without a persistent host systemd Broker service. Core MUST NOT receive a Docker socket, API endpoint, host network, privileged mode or extra capabilities; only the Broker MAY mount the rootless Docker socket. The Broker MUST run unprivileged in the rootless user namespace, resolve host UID/GID mappings from the daemon tables, and keep socket access restricted to its mapped identity across recreation.
#### Scenario: Hardened Docker-only deployment

- **WHEN** the production Compose stack is started
- **THEN** Core and Broker run as separate services from the same image revision
- **AND** only Broker mounts the rootless Docker socket
- **AND** no persistent MCP Lab host systemd Broker service is required

#### Scenario: Rootless identity mapping

- **WHEN** the Broker container starts under rootless Docker
- **THEN** the configured Broker UID/GID are resolved through the active daemon UID/GID maps
- **AND** an absent or ambiguous mapping fails closed before Broker readiness

#### Scenario: Rootless socket restart

- **WHEN** the rootless Docker daemon recreates its Unix socket
- **THEN** only the mapped Broker identity regains the required socket access
- **AND** no world-writable mode, rootful Docker-group access or privileged host helper is introduced

#### Scenario: Same-path worker bind mounts

- **WHEN** Broker launches a worker using a registered project checkout
- **THEN** every host bind source resolves at the same absolute path inside Broker and on the Docker host
- **AND** the worker receives only the frozen Broker-owned staging copy

#### Scenario: Git metadata-only publication

- **WHEN** a confirmed local publication writes a branch and commit
- **THEN** Broker can write the required Git objects, refs and reflogs
- **AND** writes to worktree files, the real Git index, repository config, hooks and external paths are denied
- **AND** the source worktree and real index remain unchanged

#### Scenario: Core has no Docker authority

- **WHEN** the Core service is inspected or compromised
- **THEN** it has no Docker socket mount or direct Docker endpoint
- **AND** worker execution remains possible only through the bounded Broker UDS protocol
