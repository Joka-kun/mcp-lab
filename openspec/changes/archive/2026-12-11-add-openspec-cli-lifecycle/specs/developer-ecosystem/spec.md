# Developer Ecosystem Specification

## ADDED Requirements

### Requirement: Bounded native OpenSpec lifecycle

MCP Lab MUST expose the pinned native OpenSpec lifecycle through fixed, bounded operations without reimplementing OpenSpec semantics or accepting arbitrary command strings.

#### Scenario: Inspect a registered OpenSpec workspace

- **WHEN** an operator requests the change/spec list or shows one named item using an ID from the MCP Lab workspace registry
- **THEN** MCP Lab resolves and revalidates the registered canonical workspace root
- **AND** invokes the pinned OpenSpec binary with fixed non-interactive JSON arguments
- **AND** returns the native output and exit status

#### Scenario: Strictly validate a change

- **WHEN** an operator validates a named change in a registered workspace
- **THEN** MCP Lab invokes native OpenSpec strict validation
- **AND** does not bypass validation or alter workspace files

#### Scenario: Archive without confirmation

- **WHEN** an operator requests archive without the explicit confirmation flag
- **THEN** MCP Lab rejects the request before resolving the workspace or starting the OpenSpec process
- **AND** leaves the active change and live specifications unchanged

#### Scenario: Archive a confirmed completed change

- **WHEN** an operator supplies a registered workspace ID, a valid active change and the confirmation flag
- **THEN** MCP Lab invokes native OpenSpec archive with validation enabled
- **AND** OpenSpec performs the native delta merge and archive operation

#### Scenario: Unsafe or unbounded process

- **WHEN** the workspace or change path is unsafe, the item name is invalid, the installed binary receipt is invalid, the process times out or output exceeds the configured cap
- **THEN** MCP Lab refuses or terminates the operation
- **AND** does not invoke a shell or silently retry with weaker validation


#### Scenario: Archive target paths are redirected

- **WHEN** the active change contains symlinked or hard-linked delta specs, the archive directory is a symlink, or an existing destination spec path is a symlink or hard link
- **THEN** MCP Lab rejects the archive request before starting the native OpenSpec process
- **AND** no path outside the selected registered workspace is modified

#### Scenario: Archive target changes during binary lookup

- **WHEN** the active change or destination path is replaced after the pinned OpenSpec binary is resolved
- **THEN** MCP Lab revalidates the registered workspace and archive targets immediately before launch
- **AND** rejects the operation if any target is no longer safe


#### Scenario: Archive target is replaced by another real path

- **WHEN** an active change directory or delta-spec destination is replaced with a different real directory or regular file during pinned-binary lookup
- **THEN** MCP Lab detects the changed filesystem identity
- **AND** rejects the archive before native execution


#### Scenario: Archive delta tree exceeds inspection budget

- **WHEN** an archive change contains more than 4,096 delta-tree entries or exceeds 32 directory levels
- **THEN** MCP Lab rejects the archive before binary lookup or native execution
- **AND** does not materialize an unbounded directory listing
