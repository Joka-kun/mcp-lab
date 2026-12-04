## ADDED Requirements

### Requirement: Developer profile includes the four mandatory upstream components

The Developer profile MUST install, configure, diagnose, update and verify Beads, OpenSpec, Codebase Memory and Superpowers as first-class MCP Lab components.

#### Scenario: Developer profile installation

- **WHEN** an operator installs the Developer profile
- **THEN** all four pinned upstream components are installed or registered through their native supported mechanisms

### Requirement: Beads is the authoritative task and dependency store

MCP Lab MUST use native Beads task, dependency, readiness, claim and completion operations and MUST NOT create a competing task database.

#### Scenario: Task dependency and readiness

- **WHEN** a task is blocked by an unfinished dependency
- **THEN** Beads reports it as not ready until the blocker is completed

#### Scenario: Evidence-gated task completion

- **WHEN** an agent attempts to close a task
- **THEN** MCP Lab requires configured verification evidence before recording completion

### Requirement: OpenSpec is the authoritative specification workflow

Significant architectural and functional changes MUST be represented in OpenSpec and validated before archive. MCP Lab MUST NOT create a competing specification engine.

#### Scenario: Change validation

- **WHEN** a change is ready for acceptance
- **THEN** the native OpenSpec CLI validates the change and spec deltas in CI

### Requirement: Codebase Memory is the authoritative structural code index

MCP Lab MUST use native Codebase Memory indexing and querying and MUST bind trusted graph results to the exact Git revision indexed.

#### Scenario: Fresh index

- **WHEN** Codebase Memory indexes a clean detached worktree at a selected commit
- **THEN** MCP Lab records commit identity, verifies coverage and representative symbol queries, and issues a freshness receipt

#### Scenario: Stale index

- **WHEN** source revision differs from the verified index receipt
- **THEN** MCP Lab marks graph results stale or refuses to use them until re-indexing succeeds

### Requirement: Superpowers remains an agent-side skill layer

MCP Lab MUST install and discover original Superpowers skills through supported agents' native plugin/marketplace mechanisms and MUST NOT run Superpowers as a background service.

#### Scenario: Agent skill discovery

- **WHEN** a supported agent is configured with the Developer profile
- **THEN** original pinned Superpowers skills are discoverable through that agent's native mechanism

### Requirement: Engineering completion is traceable

A completed engineering task MUST be traceable from requirement and OpenSpec change through Beads task, source changes, tests, commit, CI result and Codebase Memory revision receipt.

#### Scenario: Completion without evidence

- **WHEN** required tests or CI evidence are missing
- **THEN** MCP Lab refuses to report the task as complete
