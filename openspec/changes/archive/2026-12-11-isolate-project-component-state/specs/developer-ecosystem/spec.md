# Spec Delta

## ADDED Requirements

### Requirement: Project-local component payloads
MCP Lab SHALL store newly installed native component payloads in the selected project's `.state/components/` tree, independently of the SQLite registry directory.

#### Scenario: Install a component for an explicit project
- **WHEN** an operator installs a pinned native component for a selected project checkout
- **THEN** the executable and integrity receipt are written under that checkout's `.state/components/`
- **AND** registry SQLite files and other projects' component state remain unchanged

#### Scenario: Inspect a project with an unavailable registry
- **WHEN** the registry path is unavailable but the selected project is readable
- **THEN** component inventory checks the selected project's `.state/components/` independently
- **AND** status reports registry counts as unavailable or unknown without failing the entire response

### Requirement: Legacy component installation compatibility
MCP Lab SHALL discover valid existing bundled and legacy state-directory component installations before attempting another download.

#### Scenario: Reuse a legacy installation
- **WHEN** an operator inspects or installs a component and a valid receipt and executable exist only in the legacy registry-side component directory
- **THEN** MCP Lab returns and verifies that existing executable
- **AND** it does not move, overwrite, or redownload the installation

#### Scenario: Prefer project-local installation when both paths exist
- **WHEN** valid installations exist in both the project-local and legacy paths for the selected version
- **THEN** MCP Lab uses the project-local installation
- **AND** leaves the legacy installation untouched

## MODIFIED Requirements

### Requirement: Single-pass state-directory inspection
MCP Lab MUST resolve component payload state relative to the selected project checkout and distinguish missing paths from symlinks, non-directories and inspection errors without following unsafe path segments.

#### Scenario: Inspect component installation state
- **WHEN** MCP Lab checks a versioned component installation directory for a selected project
- **THEN** each existing path segment is inspected once without following symlinks
- **AND** symlinked and non-directory segments are rejected
- **AND** traversal stops at the first missing segment

### Requirement: Reuse common component-state root within one inventory request
MCP Lab MUST reuse the selected project's common component-state root lookup within one inventory request while rechecking filesystem identity on later requests.

#### Scenario: Inventory multiple executable components
- **WHEN** one inventory request checks multiple executable components for an explicit project root
- **THEN** MCP Lab inspects that project's common `.state/components/` prefix once
- **AND** checks each component/version suffix independently without following symlinks
- **AND** performs filesystem checks again on the next inventory request
