# Developer Ecosystem Specification

## ADDED Requirements

### Requirement: Lightweight component inventory

MCP Lab MUST keep ordinary status and component-inventory imports independent of modules used only for network download, archive parsing, temporary staging and installer cleanup.

#### Scenario: Inspect component inventory without installing

- **WHEN** an operator requests component status or inventory
- **THEN** MCP Lab does not import HTTP request, archive parsing, temporary-directory or cleanup modules solely to answer that request
- **AND** does not create temporary files, download artifacts or mutate installation state

### Requirement: Single validated manifest boundary

MCP Lab MUST use the validated component-manifest loader as the sole schema-validation boundary for data returned by `components.load_manifest`.

#### Scenario: Reuse a cached component manifest

- **WHEN** status, inventory or installation code consumes data returned by `components.load_manifest`
- **THEN** the loader's cached parse/validation result is reused
- **AND** callers do not repeat schema validation on the detached copy
- **AND** callers cannot mutate the private cached manifest through the returned object

### Requirement: Shared component installation evidence

MCP Lab MUST expose one internal verified installation-evidence result for callers that need component identity and integrity digests.

#### Scenario: Codebase Memory resolves its installed binary

- **WHEN** Codebase Memory requests its installed executable identity
- **THEN** the artifact layer verifies the installation receipt and binary digest once
- **AND** returns the executable path, component version, pinned artifact digest and verified binary digest together
- **AND** Codebase Memory does not reopen or reparse the same receipt
- **AND** the existing path-only status API remains compatible

#### Scenario: Preserve integrity verification

- **WHEN** a caller uses the secure status/evidence path
- **THEN** MCP Lab continues to verify the receipt schema, binary size and full binary SHA-256
- **AND** rejects tampered or malformed installations

### Requirement: Explicit reduced-assurance inventory

MCP Lab MAY skip the full executable SHA-256 calculation only for the shared CLI/MCP status summary and the MCP developer-component inventory, and MUST explicitly label those reduced-assurance results.

#### Scenario: Fast CLI/MCP status summary

- **WHEN** the shared status snapshot builds the CLI or MCP `lab_status` response
- **THEN** MCP Lab validates installation receipts, layout, binary type, size and executable metadata
- **AND** skips only the full executable SHA-256 calculation
- **AND** returns `component_integrity_status="not_checked"`
- **AND** does not imply cryptographic binary integrity from installed-component counts

#### Scenario: Fast MCP component inventory

- **WHEN** the MCP developer-component inventory requests the explicitly reduced-assurance path
- **THEN** MCP Lab still validates the installation receipt, binary type, size, executable metadata and installation layout
- **AND** skips only the full executable SHA-256 calculation
- **AND** returns `integrity_verified=false` for installed binaries
- **AND** does not change the operator CLI's full-verification default or Codebase Memory's verified-evidence path


### Requirement: Single-pass state directory inspection

MCP Lab MUST inspect each existing component-state directory segment with one no-follow metadata lookup and MUST distinguish a missing path from a symlink, a non-directory path or an inspection error.

#### Scenario: Inspect component inventory state

- **WHEN** MCP Lab checks the versioned installation directory for component status or inventory
- **THEN** it uses one no-follow metadata lookup for each path segment it reaches
- **AND** rejects symlinked and non-directory segments without following them
- **AND** stops at the first missing segment without probing deeper paths


### Requirement: Reuse common component-state root within one inventory request

MCP Lab MUST inspect the common `.state/components/` directory prefix once per component-inventory request and MUST continue to inspect each component/version suffix independently. Filesystem identity MUST NOT be cached across requests.

#### Scenario: Inventory multiple executable components

- **WHEN** a single inventory request checks more than one executable component
- **THEN** MCP Lab inspects the common `.state/components/` prefix once
- **AND** checks each component/version path separately with no-follow metadata lookups
- **AND** rechecks the filesystem on the next inventory request
