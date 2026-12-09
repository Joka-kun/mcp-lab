# Spec Delta

## ADDED Requirements

### Requirement: Bounded Codebase Memory Scout query session
MCP Lab MUST perform graph coverage validation and the requested graph operation through one on-demand Scout MCP session for each registered-workspace query.

#### Scenario: Search or trace a fresh workspace
- **WHEN** a caller requests a Codebase Memory search or trace for a registered workspace with fresh receipt and requested coverage
- **THEN** MCP Lab validates coverage and runs the requested graph operation through one pinned Scout MCP session
- **AND** returns the existing MCP Lab tool response shape

#### Scenario: Reject stale, incomplete or tampered evidence
- **WHEN** the workspace revision, requested coverage, installed component receipt or binary integrity check is invalid
- **THEN** MCP Lab refuses the graph operation and returns its existing domain error without using a weaker fallback

#### Scenario: Close the scoped native session
- **WHEN** the graph request succeeds, fails, times out or is cancelled
- **THEN** MCP Lab closes the Scout session and reaps its child process and descendants within the configured bounded cleanup
- **AND** the request-scoped child, coordination daemon and runtime socket are gone after bounded cleanup when no other native client is active
- **AND** an empty owner-only runtime directory may remain for reuse

#### Scenario: Bound session inputs and outputs
- **WHEN** MCP Lab starts a Scout session for a graph request
- **THEN** it uses the pinned executable, selected registered workspace as cwd and allowed root, fixed tool names and structured arguments
- **AND** preserves finite operation deadlines and bounded result sizes
