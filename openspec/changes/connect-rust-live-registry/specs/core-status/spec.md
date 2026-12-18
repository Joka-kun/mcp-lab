## ADDED Requirements

### Requirement: Native live observation

An explicitly selected Rust observer SHALL restrict its tools to lab_status, workspace_list, project_list, infrastructure_targets and dev_test_profiles. It SHALL read the existing registry under its maintenance barrier and query only Broker health. It SHALL NOT create, migrate or mutate state, accept paths from callers or dispatch to Python.

#### Scenario: Active registry and Broker

- **WHEN** an operator selects live observation with a valid registry and socket
- **THEN** the observer returns current inventory and consistent counts with sanitized Broker capacity

#### Scenario: Maintenance or restore

- **WHEN** the registry is locked exclusively, marked for restore or unsafe to read
- **THEN** the observer refuses inventory reads and reports unavailable state without repairing the registry

#### Scenario: Broker unavailable

- **WHEN** Broker health cannot be authenticated or read
- **THEN** status reports unknown Broker capacity and existing registry reads remain usable

#### Scenario: Profile or path supplied by client

- **WHEN** the caller attempts to select a profile, path or mutation
- **THEN** the observer rejects that call before state access

### Requirement: Read-only infrastructure inventory

Every live observer SHALL expose `infrastructure_targets` using the existing typed target projection under the registry maintenance barrier. Only `include_disabled` may be supplied, as a boolean; omission or null means false. After filtering, more than 1000 rows SHALL fail without returning a partial result. The tool SHALL NOT return credential references or execute provider operations.

#### Scenario: Registered targets

- **WHEN** registered targets include enabled and disabled entries
- **THEN** the observer returns the enabled targets sorted by name key, or all entries when `include_disabled` is true, with their typed grants and without credential references

#### Scenario: Unsafe or invalid request

- **WHEN** the registry is unavailable or the request has an undeclared argument or invalid flag type
- **THEN** the observer rejects the read without changing state or falling back to fixtures

### Requirement: Operator-approved test profile discovery

All live observer modes SHALL expose `dev_test_profiles` from operator-approved environment policy only. The tool SHALL NOT read the registry or a fixture, accept caller-supplied policy, reveal worker images or command arguments, or dispatch a worker.

#### Scenario: Operator default and override

- **WHEN** a caller supplies no workspace ID, null, or a string override key
- **THEN** the observer returns only validated profile IDs and the applicable default, using the global default for an unknown key

#### Scenario: Invalid policy or request

- **WHEN** operator policy is missing or invalid, or the request contains an invalid argument type or an undeclared argument
- **THEN** the observer rejects the call without creating or changing state

### Requirement: Shared operator registry reads

The Rust CLI SHALL read workspace list, project list, project show by ID
and workflow list (default 20, limit 1–100) from an explicitly configured
existing v10 registry. It SHALL share the observer's non-provisioning,
read-only transaction boundary, not launch Python, access a Broker socket
or open a checkout. Ordinary fixtures SHALL remain confined under /tmp.

#### Scenario: Operator state outside /tmp

- **WHEN** an operator selects a private rollback-journal registry on a trusted mount
- **THEN** CLI inventory and MCP observation agree with the canonical metadata and use their respective JSON formats

#### Scenario: Repeated activity

- **WHEN** many events refer to the same run
- **THEN** workflow list returns distinct recent receipts in last-activity order, then receipts without events, never raw request bodies

#### Scenario: Unavailable registry

- **WHEN** fixture settings conflict, maintenance is exclusive, recovery is pending or the registry is missing or unsafe
- **THEN** reads fail without a partial result, provisioning, repair or fallback

### Requirement: Explicit workspace observer
The operator MAY select a separate --live-workspace-read-only server. It SHALL retain the five base observation tools and additionally expose only workspace_metadata_status, workspace_migration_status, workspace_unregister_preview and openspec_read_artifact. The original observer SHALL retain its five-tool catalog.

#### Scenario: Scoped reads
- **WHEN** a caller supplies a registered canonical workspace UUID and only tool-specific declared arguments
- **THEN** the observer reads its metadata, receipt or dependencies under the registry maintenance barrier without creating files or changing state

#### Scenario: Refuse unsafe authority
- **WHEN** the workspace is outside the operator-selected source root, missing, reached through links, unknown, or the request overrides a path or role
- **THEN** the four added operations fail without reading arbitrary files or falling back to fixtures

### Requirement: Scoped OpenSpec artifact reads

The workspace observer SHALL read only allowlisted OpenSpec artifacts from the registered local or bound private store under its maintenance barrier, with bounded descriptor-relative file access and no provisioning or mutation.

#### Scenario: Bound artifact
- **WHEN** a caller supplies a registered workspace UUID and a valid change, artifact and optional capability
- **THEN** the observer returns the artifact content, size and SHA-256 without changing state

#### Scenario: Unsafe or conflicting store
- **WHEN** a request contains an undeclared argument, invalid name, symlink, conflicting store or active maintenance barrier
- **THEN** the observer refuses the read without falling back to another store

### Requirement: Explicit Full observer does not authorize writes

The operator MAY select `--live-full-read-only` to use the base observation tools and `host_targets` via the configured Host Gateway. The access profile SHALL be Full, but the live catalog SHALL NOT advertise mutation tools or fall through to disposable fixture dispatch. The separate `--live-writable` mode SHALL expose only explicitly implemented registry mutations, never fixture dispatch. Both existing ReadOnly modes SHALL retain their separate catalogs and MUST NOT access Full-only host targets.

#### Scenario: Explicit Full observation

- **WHEN** the operator selects `--live-full-read-only`
- **THEN** `lab_status` reports `full` and `host_targets` uses the configured gateway; registry and task writes are unavailable.

### Requirement: Explicit canonical workspace rename

The operator MAY select `--live-writable` to add only `workspace_rename` to the Full observation catalog. The writer SHALL use the existing private schema-12 registry, its exclusive maintenance barrier and an immediate SQLite transaction with foreign keys and FULL synchronization. It SHALL NOT create, migrate or repair state or expose other unqualified mutations.

#### Scenario: Atomic confirmed rename
- **WHEN** a caller supplies a canonical registered workspace UUID, valid new name and exact confirmation of its old name
- **THEN** the workspace name and matching project label are updated atomically; an identical retry is a no-op.

#### Scenario: Unsafe or failed write
- **WHEN** a request conflicts with an existing name, confirmation, maintenance lock, pending restore, unsafe file, pre-existing journal or database error
- **THEN** the writer refuses or rolls back without committing either name change.
