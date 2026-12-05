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
