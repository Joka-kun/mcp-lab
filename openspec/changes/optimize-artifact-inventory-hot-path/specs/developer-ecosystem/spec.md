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

### Requirement: Explicit fast inventory assurance

MCP Lab MAY skip the full executable SHA-256 calculation only for an explicitly requested fast inventory. It MUST still validate the installation receipt and binary metadata, and MUST report that executable integrity was not verified.

#### Scenario: Return a low-cost MCP component inventory

- **WHEN** the MCP developer-component inventory explicitly requests fast verification
- **THEN** MCP Lab validates the receipt schema, installation layout, executable type and declared size
- **AND** does not calculate the full executable SHA-256
- **AND** returns installed=true with integrity_verified=false for a valid installed component
- **AND** the operator-facing CLI retains full integrity verification by default
