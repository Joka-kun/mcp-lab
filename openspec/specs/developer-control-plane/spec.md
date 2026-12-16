# Developer Control Plane Specification

## Purpose

The typed MCP interface through which independent AI agents drive the MCP Lab engineering cycle — discovering, claiming, submitting, resuming and completing Beads tasks over the canonical Core — with bounded contexts and multi-agent claim coordination.

## Requirements

### Requirement: MCP engineering cycle interface

MCP Lab SHALL expose the engineering cycle through typed tools on its
canonical Core, calling the same application services as the CLI, with no
second server, no duplicated business logic, small schemas and bounded
returned contexts.

#### Scenario: An agent drives the engineering cycle over MCP

- **WHEN** a compatible MCP client lists ready tasks, claims one, submits an
  implementation result, runs the check and reads the results
- **THEN** every step returns a typed, bounded summary sourced from the
  shared execution state
- **AND** the read-only tool surface remains unchanged

#### Scenario: Queue and worker visibility

- **WHEN** an agent inspects the queue
- **THEN** MCP Lab reports queued and running counts, active workers,
  detected capacity and recent runs without reading raw artifacts

#### Scenario: An agent continues the same Beads task after verification

- **WHEN** an agent finds the original Beads task and reads its context
  after a check completes
- **THEN** the context reports the linked run and its next safe step without
  creating a task, changing the native status or renewing its ownership
- **AND** passing a check is not review, publication, merge or completion

#### Scenario: Objective completion

- **WHEN** an agent completes a run whose verification and approved review
  match the latest verified tree
- **THEN** MCP Lab closes the originating Beads task with the run and tree
  as evidence, retry-safe and idempotent

### Requirement: Independent agent coordination

MCP Lab SHALL let any number of independent AI clients claim and execute
engineering tasks without manual coordination, with task ownership held by
the native Beads primitives: claims carry a server-observed session principal
and a mandatory attempt token, an abandoned ownership expires with the native
lease and can be reclaimed by another session on the same run, agent activity
heartbeats the lease through an explicit authorized operation, and stale
workers are fenced by the attempt token.

#### Scenario: Several agents compete for one Beads task

- **WHEN** clients on different MCP sessions claim the same Beads task
  concurrently through the native claim primitive
- **THEN** exactly one run exists for the task and the claim result
  identifies the winning principal
- **AND** losing clients receive the recorded run and the current owner
  instead of a duplicate, and they neither create nor mutate the execution
  record nor observe the owner's attempt token

#### Scenario: An abandoned claim expires

- **WHEN** a claimed task receives no agent activity beyond the native lease
  window
- **THEN** another session may reclaim the same ownership on the task and
  claim the run, transferring ownership
- **AND** no second run is created for the task

#### Scenario: A stale worker submits a result

- **WHEN** a worker whose attempt token is no longer current submits a result
- **THEN** MCP Lab rejects the submission rather than merging it

#### Scenario: The executor identity is bound to the session

- **WHEN** a client claims a task with an arbitrary `agent_id`
- **THEN** the ownership principal derives from the server-observed MCP
  session and the supplied name is stored only as an advisory label
- **AND** a heartbeat or result from a different session principal cannot
  impersonate the owner

#### Scenario: The same session reclaims a task after losing the lease

- **WHEN** a session loses its ownership, another session reclaims the task,
  and the first session later reclaims it again
- **THEN** every ownership period carries a distinct attempt token
- **AND** results from the earlier period of the same session are rejected

#### Scenario: A missing token is never an implicit bypass

- **WHEN** an agent state change arrives without the current attempt token
- **THEN** MCP Lab rejects it explicitly instead of treating the absence as
  authorization
- **AND** the separately authorized operator path remains the only route
  that does not carry the token

#### Scenario: A claim without inputs awaits an external candidate

- **WHEN** a session claims a task without a patch or an executor
- **THEN** MCP Lab creates a run that waits in `awaiting_candidate` for the
  agent's submission instead of failing the claim
- **AND** the coordinator never dispatches that run before a candidate
  arrives

### Requirement: Beads and SQLite ownership reconciliation

MCP Lab SHALL keep one authority per responsibility — Beads owns engineering
tasks, dependencies and owners; SQLite owns execution state, attempts,
results and technical audit — and SHALL reconcile the window between a Beads
claim and its run record without an additional service.

#### Scenario: A crash between the Beads claim and the run record

- **WHEN** a process dies after claiming a task in Beads but before its run
  record is committed
- **THEN** the ownership expires with the native lease
- **AND** the next claim reclaims it and the idempotent submission creates
  the missing run without duplicating work

#### Scenario: Ownership is transferred while a run is executing

- **WHEN** a run's Beads ownership is transferred to another session while
  its attempt is executing or pending submission
- **THEN** the attempt token fences the superseded ownership
- **AND** exactly one result is recorded and the task is closed once with a
  CAS-verified receipt

#### Scenario: A transfer during completion fails the CAS close

- **WHEN** a run's task ownership is transferred between the verification
  check and the completion write
- **THEN** the guarded update finds its precondition no longer holds, writes
  nothing, and reports the transferred ownership
- **AND** the new owner closes the task with the receipt, and the closed
  task carries exactly one receipt

### Requirement: Read and authority boundary

MCP Lab SHALL enforce the read/authority boundary on its MCP surface: the
state-changing developer tools exist only in the full mode, the pure reads
are available in both modes, a pure read never refreshes the ownership lease
and never discloses the attempt token, and lease renewal is an explicit
authorized operation bound to the current owner and token.

#### Scenario: Read-only mode excludes state changes

- **WHEN** a read-only MCP client lists the tool surface
- **THEN** the state-changing developer tools (claim, submit, heartbeat,
  resume, complete) are absent
- **AND** the pure developer reads and the infrastructure reads remain
  available

#### Scenario: A read never renews or discloses ownership

- **WHEN** an agent reads the context or the results of a run
- **THEN** the native ownership lease is not refreshed by the read
- **AND** the attempt token is not disclosed by the read

#### Scenario: The lease is renewed explicitly

- **WHEN** the authorized owner renews the lease with the current attempt
  token
- **THEN** the native Beads heartbeat refreshes the lease and reports the
  ownership as current
- **AND** a foreign principal, a missing token or a superseded token is
  refused, and a transferred ownership is reported instead of silently
  renewed

### Requirement: Unified MCP source-to-review
The canonical MCP server SHALL advertise the same tool catalog for all connections and enforce authorization at invocation. File reads and workflow mutations SHALL identify a registered workspace. The server SHALL use an operator-pinned worker image, check and in-image reviewer. Candidate patches SHALL be bounded to 2 MiB and applied only in an isolated checkout. Publication SHALL require an explicit operator approval and support an exact reviewed-tree precondition.

#### Scenario: Candidate submission
- **WHEN** the current owner submits an inline patch to a run created by the MCP workflow
- **THEN** the existing broker verifies it in an isolated checkout and the trusted reviewer reviews the exact verified tree.

#### Scenario: Unregistered workspace, mismatched run or forbidden capability
- **WHEN** a caller supplies a run from a different workspace or attempts to access an untracked or symbolic file
- **THEN** the request fails before reading or mutating the foreign resource.
