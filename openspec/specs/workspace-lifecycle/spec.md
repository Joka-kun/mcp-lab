# workspace-lifecycle Specification

## Purpose

Defines how operators inspect, rename and unregister MCP Lab workspace registrations safely while preserving project files and historical execution records.

## Requirements

### Requirement: Preview workspace unregister
MCP Lab SHALL provide a bounded preview for a registered workspace without changing registry state or filesystem contents.

#### Scenario: Preview an existing registration
- **WHEN** an operator requests a preview using a registered workspace ID
- **THEN** MCP Lab returns its name, canonical path, path availability, and dependency blockers
- **AND** leaves the registry, workspace files, projects, and run history unchanged

#### Scenario: Preview an unknown registration
- **WHEN** an operator requests a preview using an unknown workspace ID
- **THEN** MCP Lab returns a not-found result without modifying state

### Requirement: Guarded workspace unregister
MCP Lab SHALL unregister only the selected workspace metadata after an explicit confirmation matching its current name and after all safety checks pass.

#### Scenario: Unregister an unused workspace
- **WHEN** an operator supplies the exact workspace ID and exact current name as confirmation for a registration with no dependent project or active workflow
- **THEN** MCP Lab removes only the registry row and reports the removed workspace identity
- **AND** leaves workspace files and historical workflow records unchanged

#### Scenario: Confirmation does not match
- **WHEN** the supplied confirmation name differs from the selected registration's current name
- **THEN** MCP Lab refuses before changing state

#### Scenario: Workspace has dependent records
- **WHEN** a project references the workspace or a queued, running, or awaiting-candidate workflow uses its ID
- **THEN** MCP Lab refuses unregister and identifies the dependency category
- **AND** leaves all state unchanged

#### Scenario: Workspace is not registered
- **WHEN** an operator attempts unregister with an unknown workspace ID
- **THEN** MCP Lab returns a not-found result without changing state

#### Scenario: Workspace files are never deleted
- **WHEN** an operator unregisters a workspace whose directory exists
- **THEN** MCP Lab removes registry metadata only and does not delete or modify any file under that directory

### Requirement: Rename registered workspace metadata

Full-mode MCP and the operator CLI SHALL rename a workspace by its existing ID and exact confirmed name. The operation SHALL keep its path, ID and history. If a linked project uses the exact previous workspace name, its name SHALL be updated atomically while retaining its ID.

#### Scenario: Rename without registration changes

- **WHEN** an authorized caller gives the registered ID, the exact current name and an unused valid name
- **THEN** the workspace and a linked project using the previous name are renamed in one transaction
- **AND** bindings, paths and execution records are preserved

#### Scenario: Invalid request or name conflict

- **WHEN** the current name does not match or a different record uses the requested name
- **THEN** the operation refuses to change either record

#### Scenario: Repeated successful request

- **WHEN** the same rename is retried and the workspace already displays the requested normalized name
- **THEN** the service returns the current workspace without writing either record
