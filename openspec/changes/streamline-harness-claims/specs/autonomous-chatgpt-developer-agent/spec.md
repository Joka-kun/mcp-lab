## ADDED Requirements

### Requirement: MCP claims resolve registered projects safely
MCP Lab SHALL infer a project for a new claim only when exactly one registered project matches the selected workspace, SHALL leave a workspace with no match standalone, and SHALL reject an explicitly supplied project that does not match before changing task ownership. Reclaiming a run SHALL preserve its existing workspace/project/task bindings and profile memory settings.

#### Scenario: Infer a unique project
- **WHEN** a new claim omits project identity and its workspace matches exactly one registered project
- **THEN** the claim binds that project before ownership is acquired

#### Scenario: Keep an unregistered workspace standalone
- **WHEN** a new claim's workspace matches no registered project and no project is explicitly supplied
- **THEN** the claim remains a standalone harness run

#### Scenario: Reject ambiguous or mismatched project selection
- **WHEN** inference has multiple matches, or an explicit project does not match the workspace
- **THEN** MCP Lab rejects the claim without changing ownership

#### Scenario: Reclaim without losing bindings
- **WHEN** an authorized claim reclaims an existing run
- **THEN** ownership is refreshed while the run's bindings and profile memory remain unchanged

### Requirement: Developer context is safe and read-only
MCP Lab SHALL provide read-only `dev_context` handoff data including `project_id` and bounded safe continuation fields, and SHALL NOT expose attempt tokens, local files or patch paths, or raw logs.

#### Scenario: Read handoff context
- **WHEN** an agent requests context for a run
- **THEN** it receives safe bounded handoff fields and project identity without secrets or file paths
- **AND** the request does not mutate run state

#### Scenario: Another chat inspects a completed change
- **WHEN** a caller reads the context of a run with a recorded Beads completion
- **THEN** the handoff points to read-only results and never suggests another submission or publication

#### Scenario: A harness continues unfinished work
- **WHEN** a caller reads a run awaiting work, verification, review or delivery
- **THEN** the handoff recommends an existing tool appropriate to the recorded phase
- **AND** reading it neither acquires ownership nor implicitly approves a publication

### Requirement: Patches use one MCP Lab verification flow
MCP Lab SHALL process patches from its connected model and externally prepared Sky agents through the same patch-submission, isolated Worker verification, and review flow.

#### Scenario: Submit either agent's patch
- **WHEN** a connected model or external Sky submits a patch
- **THEN** MCP Lab applies the same validation, Worker verification, and review requirements

### Requirement: Worker memory is operator-configured
MCP Lab SHALL accept optional positive-integer memory_bytes and positive finite cpus only from operator-owned test profiles, pass the configured values to start_run, and SHALL NOT accept a model-supplied resource limit. The Docker hard memory limit SHALL equal the reserved bytes. The deployment host python-unit profile SHALL request 3072 MiB total; independent review may use its own operator-configured budget. Broker resource caps SHALL remain independently enforced.

#### Scenario: Start with configured memory
- **WHEN** an approved profile contains a valid positive integer `memory_bytes`
- **THEN** the value is passed to `start_run` and the Broker's existing caps remain in force

#### Scenario: Reject invalid or model-provided memory
- **WHEN** profile memory is non-positive or not an integer, or a model attempts to provide a limit
- **THEN** MCP Lab rejects or ignores that input and uses only operator-approved configuration

### Requirement: Resource-only Worker admission
In automatic mode Broker SHALL NOT enforce a fixed Worker count and SHALL atomically reserve CPU, memory and PIDs. Controller IPC concurrency SHALL respect OS resource budgets.

#### Scenario: Admit independent lightweight Workers
- **WHEN** independent tasks fit the remaining CPU, memory, PID and controller budgets
- **THEN** the Broker admits them without a fixed count ceiling

#### Scenario: Release resources
- **WHEN** a Worker completes or its launch fails
- **THEN** the reservation is released exactly once

### Requirement: Durable temporary admission deferral
MCP Lab SHALL retain temporarily refused work in the queue without consuming a verification attempt or losing its candidate.

#### Scenario: Recover after resource pressure
- **WHEN** admission is temporarily refused and resources later return
- **THEN** the same candidate is retried and its wait marker is cleared after completion

### Requirement: Failure summaries are bounded and non-sensitive
MCP Lab SHALL provide a bounded useful failure summary beyond a first-512-characters-only excerpt without exposing newly collected raw logs.

#### Scenario: Report a failure safely
- **WHEN** a run fails with diagnostic output
- **THEN** the handoff contains a bounded summary useful for recovery and no raw new log content

### Requirement: Standalone harness and project registry remain supported
MCP Lab SHALL preserve standalone harness behavior and use the existing single project registry for project inference and identity.

#### Scenario: Run without a registered project
- **WHEN** a harness run has no registered project match
- **THEN** standalone execution remains available without creating another registry
