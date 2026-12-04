# Platform Specification

## ADDED Requirements

### Requirement: Unified self-hosted product

MCP Lab MUST provide one coherent self-hosted product for AI-assisted software development and controlled infrastructure operations.

#### Scenario: Operator checks product readiness

- **WHEN** an operator requests MCP Lab status
- **THEN** Core readiness is reported separately from profile readiness
- **AND** uninstalled or unqualified upstream components are not reported as ready

### Requirement: Mandatory Developer Ecosystem

The Developer profile MUST support Beads, OpenSpec, Codebase Memory and Superpowers as first-class upstream components. MCP Lab MUST NOT implement competing task, specification, code-graph or agent-methodology engines.

#### Scenario: Developer profile readiness

- **WHEN** the Developer profile is reported ready
- **THEN** each component has passed its native workflow contract
- **AND** exact version, artifact identity and qualification evidence are available

### Requirement: One canonical MCP Core

MCP Lab MUST expose one canonical product MCP server to ChatGPT and local agents. The actual server implementation MUST be the sole executable source of tool registration.

#### Scenario: Client connects

- **WHEN** a compatible MCP client initializes and lists tools
- **THEN** it discovers the canonical MCP Lab tool surface
- **AND** calls to read-only status tools return truthful product state

### Requirement: Bounded native adapters

Future native CLI adapters MUST use fixed executables, structured argv, explicit workspace cwd, environment allowlists, deadlines and output limits. They MUST NOT accept arbitrary shell command strings.

#### Scenario: Invalid operation

- **WHEN** a caller supplies an unknown operation or unsafe path
- **THEN** the request is rejected before process execution
- **AND** no shell is invoked

### Requirement: Codebase index revision freshness

MCP Lab MUST NOT rely on Codebase Memory graph results unless successful indexing for the exact Git revision and relevant coverage checks have completed.

#### Scenario: Stale index

- **WHEN** the indexed Git revision differs from the requested revision or coverage is incomplete
- **THEN** the graph evidence is marked stale or partial
- **AND** is not presented as describing the requested revision

### Requirement: Infrastructure privilege boundaries

Infrastructure capabilities MUST be read-only by default. Privileged or destructive actions MUST use named operations, least-privilege helpers, explicit confirmation and audit records.

#### Scenario: Destructive operation without confirmation

- **WHEN** a destructive action is requested without required authorization and confirmation
- **THEN** the operation is refused without execution

### Requirement: Independent component lifecycle

Each upstream component MUST have an exact version pin, artifact verification, health check, update and rollback path. Updating one component MUST NOT force unrelated component upgrades.

#### Scenario: Upgrade verification fails

- **WHEN** a candidate fails checksum, compatibility or health verification
- **THEN** the active version remains unchanged
- **AND** the previous verified version remains available for rollback
