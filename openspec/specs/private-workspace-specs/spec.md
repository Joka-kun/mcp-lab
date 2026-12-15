# private-workspace-specs Specification

## Purpose

Store OpenSpec artifacts independently of managed source directories while retaining the upstream lifecycle.

## Requirements

### Requirement: Private specification lifecycle
MCP Lab SHALL support isolated native OpenSpec operations using a stable workspace ID without writing metadata into an uninitialized source checkout.

#### Scenario: First use
- **WHEN** an authorized writer creates the first change in a project without an OpenSpec tree
- **THEN** a private tree is created outside the checkout and all operations use that tree

#### Scenario: Existing data
- **WHEN** a local tree exists
- **THEN** the adapter retains it and refuses to choose between conflicting private and local trees

#### Scenario: Lookup before initialization
- **WHEN** a caller inspects readiness or lists changes in a new project
- **THEN** no persistent specification storage is created

#### Scenario: Recovery
- **WHEN** a backup containing private specifications is restored
- **THEN** the verified specification data and its history are recovered with the registry
