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

### Requirement: MCP Lab-owned workspace registry

MCP Lab MUST maintain its own local workspace registry without relying on an external project registry. The registry MUST store only workspace metadata and MUST NOT discover or register directories automatically.

#### Scenario: Explicit workspace registration

- **WHEN** an operator supplies a workspace name and an existing absolute directory path
- **THEN** MCP Lab canonicalizes the path and stores a unique workspace record in its local state
- **AND** registration does not scan the host, read project contents, invoke Git or contact an external service

#### Scenario: Duplicate workspace registration

- **WHEN** an operator registers the same canonical path and name again
- **THEN** MCP Lab returns the existing record without creating a duplicate
- **AND** a conflicting name or path is rejected without modifying existing records

#### Scenario: Private local state

- **WHEN** MCP Lab initializes its local state
- **THEN** the embedded schema-versioned SQLite database is stored outside the Git working tree by default
- **AND** its directory and database are restricted to the current user
- **AND** no external database service is required

### Requirement: Unified self-hosted product

MCP Lab MUST provide one coherent self-hosted product for AI-assisted software development and controlled infrastructure operations.

#### Scenario: Operator checks product readiness

- **WHEN** an operator requests MCP Lab status
- **THEN** Core readiness is reported separately from profile readiness
- **AND** local-state readiness and registered workspace count are reported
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
- **AND** calls to status and workspace metadata tools return truthful product state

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


### Requirement: Core-level freshness-gated Scout graph access

MCP Lab SHALL expose bounded read-only Codebase Memory graph operations only through its canonical Core, resolving registered workspaces and verifying the exact-revision receipt, installed binary identity, clean Git state and requested file coverage before every graph call.

#### Scenario: Search is restricted to verified files

- **WHEN** an agent calls `codebase_search` with a registered workspace and one or more receipt-verified repository-relative paths
- **THEN** MCP Lab SHALL invoke only the upstream Scout `search_graph` operation, constrain results to those exact paths, and return the verified Git revision and coverage list

#### Scenario: Trace is navigation-only

- **WHEN** an agent calls `codebase_trace` with a registered workspace and verified coverage paths
- **THEN** MCP Lab SHALL invoke only the upstream Scout `trace_path` operation and mark the result as navigation-only
- **AND** source citations SHALL be resolved through `codebase_search` against explicitly verified paths

#### Scenario: Stale or dirty workspace

- **WHEN** the workspace HEAD, working tree, installed Codebase Memory artifact/binary identity, receipt root or requested coverage differs from the receipt
- **THEN** MCP Lab SHALL reject the graph query before invoking the graph operation
- **AND** MCP Lab SHALL NOT silently reindex or repair the workspace

#### Scenario: Unregistered workspace

- **WHEN** an agent supplies an unknown workspace identifier
- **THEN** MCP Lab SHALL reject the request without accepting an arbitrary filesystem path

#### Scenario: No maintenance tools exposed

- **WHEN** an agent lists MCP Lab tools
- **THEN** the Core SHALL expose only the read-only Scout graph operations and SHALL NOT expose upstream indexing, deletion, trace-ingestion or ADR mutation tools

### Requirement: Concurrent component installation is serialized

MCP Lab MUST serialize installation attempts for the same component version and platform across concurrent processes. The installer MUST acquire a private per-target advisory lock before checking or publishing the installation, MUST revalidate the target after acquiring the lock, and MUST fail closed if the lock file is unsafe.

#### Scenario: Two callers install the same component concurrently

- **WHEN** two MCP Lab bootstrap or install operations request the same component version and platform at the same time
- **THEN** only one caller downloads and publishes the artifact
- **AND** the other caller waits, verifies the completed installation receipt and returns the same installed binary
- **AND** no partial installation is exposed

#### Scenario: Unsafe lock file

- **WHEN** the per-target lock path is a symlink, is not a regular file, is not owned by the current user, or has permissions other than 0600
- **THEN** MCP Lab rejects the installation before downloading or replacing any artifact

#### Scenario: Existing installation is invalid

- **WHEN** a caller acquires the lock and finds an existing target without a valid integrity receipt
- **THEN** MCP Lab refuses to overwrite the target automatically
- **AND** the operator must use an explicit recovery or repair workflow

### Requirement: Release archive expansion is bounded

MCP Lab MUST enforce a maximum total declared uncompressed payload size while scanning every member of a downloaded release archive. The limit MUST apply to all members, not only the executable selected for extraction, and MUST be checked before accepting the archive.

#### Scenario: Archive exceeds the expansion budget

- **WHEN** the sum of declared member sizes exceeds the installer expansion limit
- **THEN** MCP Lab rejects the archive before extracting or publishing an executable
- **AND** temporary staging files are removed

#### Scenario: Unselected archive members contribute to the limit

- **WHEN** large documentation, data or other non-executable members push the archive over the expansion limit
- **THEN** MCP Lab rejects the archive even though those members would not be extracted

#### Scenario: Archive remains within bounds

- **WHEN** every member is valid and the total declared payload size remains within the limit
- **THEN** MCP Lab continues to enforce the existing path, member-count, executable-size and SHA-256 checks
