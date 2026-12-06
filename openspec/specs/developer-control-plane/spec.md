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

#### Scenario: Objective completion

- **WHEN** an agent completes a run whose verification and approved review
  match the latest verified tree
- **THEN** MCP Lab closes the originating Beads task with the run and tree
  as evidence, retry-safe and idempotent

### Requirement: Independent agent coordination

MCP Lab SHALL let any number of independent AI clients claim and execute
engineering tasks without manual coordination, with task ownership held by
the native Beads primitives: claims carry a server-observed session principal
and a server-generated attempt token, an abandoned ownership expires with the
native lease and can be reclaimed by another session on the same run, agent
activity heartbeats the lease, and stale workers are fenced by the attempt
token.

#### Scenario: Several agents compete for one Beads task

- **WHEN** clients on different MCP sessions claim the same Beads task
  concurrently through the native claim primitive
- **THEN** exactly one run exists for the task and the claim result
  identifies the winning principal
- **AND** losing clients receive the recorded run and the current owner
  instead of a duplicate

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