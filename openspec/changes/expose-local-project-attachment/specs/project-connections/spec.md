# Delta: project-connections

## ADDED Requirements

### Requirement: Explicit MCP local Git project attachment

The canonical MCP server SHALL expose local Git attachment in full mode and saved project listing in both modes, reusing the existing project attachment service. It SHALL NOT initialize or modify the source checkout or discover projects except on an explicit catalog request.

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

### Requirement: Bounded local project discovery

MCP Lab SHALL discover Git roots only within one operator-configured catalog and only in response to an explicit discovery request. Catalog discovery SHALL skip hidden paths, symlinks, invalid Git roots and linked Git metadata. It SHALL limit traversal to two levels and a fixed entry budget.

#### Scenario: Catalog lookup

- **WHEN** a caller requests discovery for a name or relative path
- **THEN** results identify verified Git roots within the configured catalog and include the existing project identity when registered
- **AND** discovery makes no changes to the registry or source checkouts

#### Scenario: Scoped management connection

- **WHEN** a client connects in project-management mode
- **THEN** it can attach a selected verified catalog root and retains the read-only tool set
- **AND** it cannot attach paths outside the catalog or mutate workspaces, workflows or infrastructure directly
