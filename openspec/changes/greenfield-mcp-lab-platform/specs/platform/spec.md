## ADDED Requirements

### Requirement: MCP Lab is one self-hosted infrastructure and developer platform

MCP Lab MUST provide one coherent installation, configuration, security, integration and lifecycle model for infrastructure capabilities and AI developer workflows.

#### Scenario: Unified product profile

- **WHEN** an operator installs the supported product profile
- **THEN** the platform exposes authorized infrastructure and developer capabilities through one canonical MCP Core

### Requirement: One canonical MCP Core

MCP Lab MUST use one canonical MCP server and one authoritative tool registry. Capability packs MUST remain replaceable without a redundant generic gateway.

#### Scenario: ChatGPT transport

- **WHEN** ChatGPT connects through the official OpenAI tunnel-client
- **THEN** the tunnel launches the canonical MCP server over STDIO

#### Scenario: Local agent transport

- **WHEN** a local compatible agent connects
- **THEN** it launches the same canonical MCP server over STDIO and receives the same authorized tool contracts

### Requirement: Default execution is least-privilege

The default MCP Core MUST run without root privileges, unrestricted shell execution or unrestricted Docker socket access. Mutating capabilities MUST be separately authorized and require explicit confirmation when their impact warrants it.

#### Scenario: Unprivileged default

- **WHEN** the default Core starts
- **THEN** it has no raw Docker socket, no root execution and no generic shell tool

#### Scenario: Destructive operation

- **WHEN** an agent requests a destructive or externally visible mutation
- **THEN** the operation is denied unless its capability policy and required confirmation are satisfied

### Requirement: Component lifecycle is independently managed

MCP Lab MUST pin, diagnose, update, back up, restore and roll back independently managed upstream components without requiring unrelated upgrades.

#### Scenario: Independent component update

- **WHEN** an operator updates one Developer Ecosystem component
- **THEN** the platform verifies compatibility and changes only that component's pinned version and state
