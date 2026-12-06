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
engineering tasks without manual coordination: claims carry agent identity
and attempt identity, an abandoned claim expires and can be reclaimed by
another agent on the same run, agent activity refreshes the lease, and
stale workers are fenced.

#### Scenario: Several agents compete for one Beads task

- **WHEN** clients with different agent identifiers claim the same Beads
  task concurrently
- **THEN** exactly one run exists for the task and the claim result
  identifies the winning agent
- **AND** losing clients receive the recorded run instead of a duplicate

#### Scenario: An abandoned claim expires

- **WHEN** a claimed run receives no agent activity beyond the lease window
- **THEN** another agent may reclaim the same run, transferring ownership
- **AND** no second run is created for the task

#### Scenario: A stale worker submits a result

- **WHEN** a worker whose attempt is no longer current submits a result
- **THEN** MCP Lab rejects the submission rather than merging it