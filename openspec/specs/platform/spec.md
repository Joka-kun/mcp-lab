# platform Specification

## Purpose
MCP Lab is one coherent self-hosted product for AI-assisted software development and controlled infrastructure operations. This capability owns the product boundary: standalone installation, configuration, update and recovery with no external control-plane prerequisite, the single primary Docker distribution, the one canonical MCP Core, and the read-only infrastructure diagnostic foundation on which named, authorized mutations are layered.

## Requirements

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

#### Scenario: Isolated container install

- **WHEN** an operator builds the standalone runtime and starts the MCP stdio service
- **THEN** the runtime uses the locked Python dependency set and starts as a non-root user
- **AND** the workspace registry persists in a dedicated state volume across invocations
- **AND** the default container has no network access, host volumes, published ports or Docker control socket

#### Scenario: Operator checks product readiness

- **WHEN** an operator requests MCP Lab status
- **THEN** Core readiness is reported separately from profile readiness
- **AND** local-state readiness and registered workspace count are reported
- **AND** uninstalled or unqualified upstream components are not reported as ready

#### Scenario: Developer profile is partially qualified

- **WHEN** an operator checks product status and at least one mandatory Developer component has installation or qualification evidence, but not every mandatory component is both installed and qualified
- **THEN** the Developer profile status is `partial`
- **AND** the Developer profile is `qualified` only when every mandatory component is installed and qualified
- **AND** the Developer profile is `pending` when no mandatory component has installation or qualification evidence

### Requirement: Mandatory Developer Ecosystem

The Developer profile MUST support Beads, OpenSpec, Codebase Memory and Superpowers as first-class upstream components. MCP Lab MUST NOT implement competing task, specification, code-graph or agent-methodology engines.

#### Scenario: Task ownership for developing MCP Lab itself

- **WHEN** a contributor records work or dependencies for the MCP Lab source repository
- **THEN** the repository-managed Beads registry is the authoritative work-item store for developing MCP Lab
- **AND** its tracked seed provides stable task IDs while live task state remains local to the checkout
- **AND** artifact qualification runs in disposable Beads fixtures without changing the live task store
- **AND** MCP Lab SQLite records execution attempts and recovery state without duplicating Beads tasks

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

### Requirement: Universal infrastructure target adapters

Infrastructure integrations MUST use provider adapters and explicitly configured named targets. Each adapter MUST expose bounded typed capabilities; target data MUST NOT become arbitrary commands or URLs. MCP Lab MUST support multiple Docker Engine targets through named SSH contexts. Host/network diagnostics MUST identify whether they describe the local namespace or a selected remote target. Adding a provider MUST NOT require a second MCP registry or raw host socket.

#### Scenario: Operator selects one of several configured Docker targets

- **WHEN** an operator requests inventory for a named configured Docker SSH context
- **THEN** MCP Lab queries only that context using its fixed Docker inventory operations
- **AND** an unconfigured context name is rejected before process execution
- **AND** no host or target discovery is performed

#### Scenario: The canonical MCP server exposes infrastructure capabilities

- **WHEN** an operator starts the canonical MCP Lab server
- **THEN** bounded infrastructure diagnostics and registered-target tools share the same MCP Core as developer tools
- **AND** MCP Lab does not require a separate infrastructure deployment or administration profile

### Requirement: Infrastructure privilege boundaries

Infrastructure reads MUST be bounded and target-scoped. Host/network diagnostics MUST describe only observable namespaces and MUST NOT scan arbitrary targets. Initial Docker inventory uses explicit SSH contexts and fixed read-only queries; SSH is transport, not authorization. Core MUST NOT mount or connect to a local Docker socket. Mutations MUST use named operations and the shared authorization, confirmation and audit policy.

#### Scenario: Operator reads host and network diagnostics

- **WHEN** an operator requests infrastructure diagnostics
- **THEN** MCP Lab reports bounded platform, runtime-namespace, storage, interface and route metadata
- **AND** the response identifies a container namespace when detectable and otherwise reports scope as unknown
- **AND** the operation does not initialize product state, scan remote targets or change host/network state

#### Scenario: Operator reads Docker inventory

- **WHEN** an operator requests Docker inventory with a configured SSH Docker context
- **THEN** MCP Lab verifies that the selected context endpoint uses SSH and runs only a fixed bounded container-list query
- **AND** the response omits container commands, labels, environment variables and other secret-bearing metadata
- **AND** a missing, invalid or unreachable context is reported as unavailable without falling back to the local Docker socket

#### Scenario: Default deployment has no Docker access

- **WHEN** MCP Lab runs in its default isolated Compose deployment without an SSH Docker context
- **THEN** Docker inventory is reported unavailable
- **AND** the container receives no Docker socket mount and exposes no container mutation operation

#### Scenario: The primary deployment has no registered remote targets

- **WHEN** the operator starts the single primary Compose deployment without registering remote targets
- **THEN** local developer workflows remain usable and remote infrastructure operations report that no target is configured
- **AND** the Core receives no Docker socket and does not discover or connect to remote hosts

#### Scenario: Destructive operation without confirmation

- **WHEN** a destructive action is requested without required authorization and confirmation
- **THEN** the operation is refused without execution

### Requirement: Independent component lifecycle

Each upstream component MUST have an exact version pin, artifact verification, health check, update and rollback path. Updating one component MUST NOT force unrelated component upgrades.

#### Scenario: Upgrade verification fails

- **WHEN** a candidate fails checksum, compatibility or health verification
- **THEN** the active version remains unchanged
- **AND** the previous verified version remains available for rollback

#### Scenario: Operator checks component health

- **WHEN** an operator requests a health check for an installed native component
- **THEN** MCP Lab verifies the pinned installation receipt and binary digest
- **AND** invokes only the component's fixed version probe through the shared bounded process runner
- **AND** reports healthy only when the process exits successfully and returns the pinned version
- **AND** leaves activation and component files unchanged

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

#### Scenario: Exact upstream coverage response

- **WHEN** Codebase Memory returns coverage results for a graph request
- **THEN** MCP Lab SHALL require exact path totals, a complete non-paginated response, and exactly one row whose requested and normalized paths match each requested path
- **AND** MCP Lab SHALL reject duplicate, malformed, missing, unrequested or mismatched rows before treating the index evidence as fresh

### Requirement: Read-only host diagnostics

The operator CLI SHALL report a fixed set of platform, Docker availability and state storage indicators without initializing state or connecting to the Docker socket.

#### Scenario: An operator checks a new host

- **WHEN** the operator invokes `mcp-lab doctor` with an absent state directory
- **THEN** the CLI reports the directory is missing and leaves it absent

### Requirement: Shared bounded native process supervision

MCP Lab MUST supervise trusted upstream CLI processes with a finite execution deadline, bounded captured output and complete process-group cleanup. The shared mechanism MUST NOT accept arbitrary shell command strings or own adapter-specific workspace and permission policy.

#### Scenario: Native process completes

- **WHEN** an adapter invokes a trusted executable with a fixed argument vector, explicit working directory and environment
- **THEN** MCP Lab captures stdout and stderr concurrently
- **AND** returns the native exit status and output to the calling adapter

#### Scenario: Native process exceeds its deadline

- **WHEN** the process or a descendant keeps the operation alive beyond its deadline
- **THEN** MCP Lab terminates the process group
- **AND** reaps the original process
- **AND** returns a bounded timeout error to the adapter

#### Scenario: Native process exceeds an output budget

- **WHEN** stdout, stderr or their combined size exceeds the configured output budget
- **THEN** MCP Lab terminates the process group
- **AND** returns a bounded output-limit error
- **AND** does not continue buffering unbounded output

#### Scenario: Invalid process request

- **WHEN** an adapter supplies an invalid argv, environment or output budget
- **THEN** MCP Lab rejects the request before starting a child process
- **AND** no shell is invoked

#### Scenario: Original process exits before a descendant

- **WHEN** the original process exits but a descendant remains in its process group
- **THEN** MCP Lab terminates the remaining descendant before returning
- **AND** the descendant cannot continue background work after the adapter operation completes
