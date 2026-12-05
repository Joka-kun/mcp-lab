# Platform Specification

## ADDED Requirements

### Requirement: Self-hosted control-plane independence

MCP Lab MUST install, configure, operate, update, back up and recover as a standalone product. No preinstalled Home Lab, external project registry, AI-dev service, connector or host-management daemon may be required as a bootstrap prerequisite, runtime dependency or source of truth.

#### Scenario: Clean-host bootstrap

- **WHEN** an operator installs MCP Lab on a host with no other home-lab control plane
- **THEN** MCP Lab can initialize its own configuration, workspace metadata and required developer-tool bootstrap
- **AND** readiness is determined only from MCP Lab's own state and verified upstream component evidence

#### Scenario: External Home Lab is unavailable

- **WHEN** an installed Home Lab or its AI-dev/project-registry services are absent, disabled or unreachable
- **THEN** MCP Lab installation, project operations, developer workflows and recovery continue without attempting to call those services

#### Scenario: Optional migration from an existing installation

- **WHEN** an operator explicitly requests migration of selected data from another host-management system
- **THEN** MCP Lab performs a separately scoped and reviewable import
- **AND** the imported data does not become an implicit runtime dependency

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
