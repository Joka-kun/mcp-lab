# infrastructure-control Specification

## Purpose
Provides one controlled MCP Lab interface for operating explicitly registered local and remote infrastructure through typed provider operations, with shared authorization, bounded execution, audit and recovery.

## Requirements

### Requirement: Explicit infrastructure targets
MCP Lab MUST operate only on targets explicitly registered by an operator and MUST identify each target by a stable MCP Lab ID and provider type.

#### Scenario: An operator registers a target
- **WHEN** an operator registers a local or remote target with its provider and connection settings
- **THEN** MCP Lab stores the target and exposes only its stable ID and non-secret summary

#### Scenario: A target is not registered
- **WHEN** an operation references an unknown target or a host discovered through a scan
- **THEN** MCP Lab rejects it without attempting network or process access

### Requirement: Typed infrastructure operations
MCP Lab MUST expose a single operation catalogue whose operations have fixed identifiers, typed inputs, declared targets, risk classes and provider adapters; caller input MUST NOT become a shell command.

#### Scenario: An operation is supported
- **WHEN** a caller selects a registered target and a published operation with valid typed arguments
- **THEN** MCP Lab validates the target, operation, arguments and resource scope before execution

#### Scenario: A caller supplies command text
- **WHEN** a caller asks MCP Lab to execute arbitrary shell text or an undeclared provider operation
- **THEN** MCP Lab rejects the request before starting a process

### Requirement: Scoped authorization and confirmation
MCP Lab MUST apply one policy to the target, operation and resource scope; read-only actions need no confirmation, changes require explicit intent, destructive actions require a separate confirmation, and critical changes require a reviewed plan and recovery method.

#### Scenario: Destructive action is not confirmed
- **WHEN** a destructive action has no unexpired confirmation bound to its exact target and arguments
- **THEN** MCP Lab does not execute it and reports the missing confirmation

#### Scenario: Confirmation is replayed for another action
- **WHEN** a confirmation is used with a different target, operation, arguments or expired plan
- **THEN** MCP Lab rejects it and preserves the original audit record

### Requirement: Bounded and recoverable execution
Every infrastructure operation MUST have a finite deadline, bounded input and output, cancellation behavior where supported, idempotency semantics and a durable execution record that can be reconciled after restart.

#### Scenario: A request is repeated
- **WHEN** MCP Lab receives the same idempotency key and operation intent again
- **THEN** it returns or reconciles the recorded operation instead of duplicating a non-idempotent change

#### Scenario: Core restarts during an operation
- **WHEN** MCP Lab restarts while an operation is pending or running
- **THEN** it marks the attempt interrupted, retains its audit evidence and permits safe reconciliation without silently replaying a destructive action

### Requirement: Audited infrastructure actions
MCP Lab MUST durably record each operation's actor/channel, target ID, operation ID, risk class, redacted arguments, confirmation, timestamps, outcome and provider evidence without storing credentials or secret values.

#### Scenario: An operation completes
- **WHEN** a read or change operation succeeds, fails, times out or is cancelled
- **THEN** MCP Lab records its final outcome and bounded evidence in the local audit history

#### Scenario: Audit storage is unavailable
- **WHEN** MCP Lab cannot durably record a required operation receipt
- **THEN** it fails closed and does not start a state-changing operation

### Requirement: Restricted remote execution
Remote operations MUST use verified SSH host keys, per-target credentials and a restricted typed executor; MCP Lab MUST NOT expose a raw remote shell or forward an unrestricted Docker socket/API to an agent.

#### Scenario: Remote host key changes
- **WHEN** the server presents a key that differs from the target's pinned host key
- **THEN** MCP Lab stops before authentication or execution and reports a host identity error

#### Scenario: SSH is restricted to the executor
- **WHEN** MCP Lab connects using a managed executor credential
- **THEN** the remote side accepts only the versioned MCP Lab operation protocol and rejects shell, PTY and forwarding requests

### Requirement: Docker management adapter
MCP Lab MUST provide Docker inventory, inspect, bounded logs and resource statistics plus named lifecycle, image, network and volume operations for registered Docker targets.

#### Scenario: Docker inventory is requested
- **WHEN** an operator requests a Docker snapshot for a registered target
- **THEN** MCP Lab returns bounded container, image, network and volume metadata without commands, labels, secrets or environment values

#### Scenario: A Docker lifecycle operation is requested
- **WHEN** an operator requests start, stop, restart, pause or unpause for an identified container
- **THEN** MCP Lab verifies the selected target/resource and applicable confirmation policy before executing the named operation

#### Scenario: A destructive Docker resource operation is requested
- **WHEN** an operator requests removal of a container, image, network or volume
- **THEN** MCP Lab previews affected resources and requires a separate target-and-arguments-bound confirmation before removal

### Requirement: Docker Compose management adapter
MCP Lab MUST manage only explicitly registered Compose projects and MUST validate their canonical project roots and effective configuration before lifecycle or update operations.

#### Scenario: An unregistered Compose project is requested
- **WHEN** a caller supplies an arbitrary Compose file path
- **THEN** MCP Lab rejects it without opening or executing the file

#### Scenario: A registered Compose project is updated
- **WHEN** an operator requests an update for a registered project
- **THEN** MCP Lab previews the effective configuration and changes, applies the operation under its risk policy, verifies health and retains a usable rollback point

### Requirement: Linux and network adapters
MCP Lab MUST expose named host diagnostics, process/service/log observations and bounded connectivity checks for registered targets; system or network changes MUST remain separately authorized operations.

#### Scenario: A diagnostic is requested
- **WHEN** a caller requests diagnostics for a registered host
- **THEN** MCP Lab returns only the named, bounded data for that host and does not probe unrelated addresses

#### Scenario: A system or network mutation is requested
- **WHEN** a caller requests a service, filesystem or network setting change
- **THEN** MCP Lab applies its declared risk policy and requires an explicit rollback or recovery path for critical changes

### Requirement: One deployment and one authority model
Infrastructure management MUST use the canonical MCP Lab Core, local SQLite execution state and the primary Compose deployment; it MUST NOT require Home Lab, a second control service, a second database, or a separate administrative deployment profile.

#### Scenario: MCP Lab starts with infrastructure management
- **WHEN** the operator starts the primary MCP Lab deployment
- **THEN** the same Core exposes its enabled developer and infrastructure capabilities while preserving the Core's privilege boundary

#### Scenario: MCP Lab runs without a remote target
- **WHEN** no remote targets are configured or the network is unavailable
- **THEN** local development and local diagnostics remain usable and no remote dependency is required

### Requirement: Bounded Linux module observation
The Linux provider SHALL support an explicitly granted read-only kernel module inventory using a fixed command without caller arguments.

#### Scenario: Granted Linux module inventory
- **WHEN** an authorized operator runs the named observation for a Linux target
- **THEN** the result returns bounded module names, sizes and reference counts and issues no module changes.
