# Delta: project-connections

## ADDED Requirements

### Requirement: Explicit MCP local Git project attachment

The canonical MCP server SHALL expose local Git attachment in full mode and saved project listing in both modes, reusing the existing project attachment service. It SHALL NOT initialize or modify the source checkout or automatically discover projects.

#### Scenario: Explicit valid Git root

- **WHEN** an authorized full-mode client attaches an existing absolute local Git root visible to the server
- **THEN** the project and workspace are recorded and returned with stable identifiers
- **AND** repeating the same attachment returns the existing record

#### Scenario: Invalid or conflicting attachment

- **WHEN** a caller supplies a missing, relative, non-Git or non-root path or conflicts with an existing binding
- **THEN** the attachment is refused without replacing an existing binding or initializing Git

#### Scenario: Read-only connection

- **WHEN** a client connects in read-only mode
- **THEN** it can list saved projects but cannot call the project attachment tool
