# Platform Specification

## ADDED Requirements

### Requirement: Unified self-hosted product

MCP Lab MUST provide one coherent self-hosted product for AI infrastructure operations and AI-assisted software development. Both domains MUST share the same installation, configuration, authorization, diagnostics, audit and component-lifecycle model.

#### Scenario: Operator installs a profile

- **WHEN** an operator selects the Core, Developer or Infrastructure profile
- **THEN** MCP Lab installs only the selected pinned components
- **AND** reports exact versions, readiness and unmet prerequisites
- **AND** does not modify unrelated host services or reuse another operator's credentials

### Requirement: Mandatory Developer Ecosystem

The official Developer profile MUST install and support Beads, OpenSpec, Codebase Memory and Superpowers as first-class components. MCP Lab MUST use their native implementations and MUST NOT implement competing task, specification, code-graph or agent-methodology engines.

#### Scenario: Developer profile readiness

- **WHEN** the Developer profile is marked ready
- **THEN** Beads task/dependency operations, OpenSpec change/validation operations, Codebase Memory indexing/query/coverage operations and Superpowers skill discovery have each passed native contract checks
- **AND** each component's exact version and artifact identity are reported

### Requirement: One canonical MCP Core

MCP Lab MUST expose one canonical product MCP server to ChatGPT and local agents. The Core MUST own product-specific authorization, validation, audit and capability readiness. It MUST delegate domain algorithms to native upstream components.

#### Scenario: Client connects

- **WHEN** a compatible client connects through the official tunnel-client or MCP stdio
- **THEN** it discovers the canonical MCP Lab tool surface
- **AND** unauthorized or unavailable capabilities fail with deterministic errors

### Requirement: Bounded native adapters

The Core MUST invoke native developer CLIs using fixed executables and structured argv. It MUST enforce workspace scope, environment allowlists, deadlines, output limits and cancellation. It MUST NOT accept arbitrary shell command strings.

#### Scenario: Invalid command input

- **WHEN** a caller supplies an unknown operation, unsafe path or unsupported argument
- **THEN** the request is rejected before process execution
- **AND** no shell is invoked

### Requirement: Codebase index revision freshness

MCP Lab MUST NOT rely on Codebase Memory results unless a successful fresh indexing operation has completed for the exact Git revision under analysis and the relevant coverage checks pass.

#### Scenario: Stale index

- **WHEN** the index revision differs from the requested Git revision or coverage is incomplete/unknown
- **THEN** MCP Lab marks the graph evidence stale or partial
- **AND** does not claim that graph results describe the requested revision

### Requirement: Infrastructure privilege boundaries

Infrastructure capabilities MUST be read-only by default. Privileged or destructive actions MUST use named operations, least-privilege helpers, explicit confirmation and audit records. The Core MUST NOT receive unrestricted root, shell or Docker socket access.

#### Scenario: Destructive operation

- **WHEN** a caller requests a destructive infrastructure action without the required authorization and confirmation
- **THEN** MCP Lab refuses the operation without executing it

### Requirement: Independent component lifecycle

Each upstream component MUST have an exact version pin, artifact verification, health check, update and rollback path. Updating one component MUST NOT force unrelated component upgrades.

#### Scenario: Component upgrade fails

- **WHEN** a new component version fails checksum, compatibility or health verification
- **THEN** the active version remains unchanged
- **AND** the previous verified version remains available for rollback

### Requirement: Evidence-based completion

MCP Lab MUST require actual tests, source commit and revision-specific Codebase Memory evidence before a Beads task can be reported complete. Significant changes MUST have an OpenSpec record and verified archive.

#### Scenario: Incomplete implementation

- **WHEN** code changes exist but required tests or index evidence are missing
- **THEN** the task remains open or blocked
- **AND** the roadmap does not mark the capability complete
