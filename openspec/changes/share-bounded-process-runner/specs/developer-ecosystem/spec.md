# Developer Ecosystem Specification

## ADDED Requirements

### Requirement: Shared bounded native process execution

MCP Lab MUST use one internal process runner for native adapters that require the same bounded subprocess lifecycle, while preserving each adapter's explicit command and permission boundary.

#### Scenario: Execute a native operation

- **WHEN** a trusted adapter invokes an allowlisted native operation
- **THEN** it supplies a fixed argument vector, explicit working directory and allowlisted environment
- **AND** the shared runner captures stdout and stderr concurrently under a monotonic deadline
- **AND** no shell or arbitrary command-string interface is used

#### Scenario: Enforce output budgets

- **WHEN** a native process exceeds its per-stream or configured aggregate output limit
- **THEN** the runner terminates its complete process group
- **AND** returns a bounded failure without retaining unbounded output

#### Scenario: Terminate descendants

- **WHEN** the command times out, fails its output budget or its adapter exits while descendants remain
- **THEN** the runner terminates the complete process group
- **AND** no child may continue running after the adapter returns

#### Scenario: Preserve adapter semantics

- **WHEN** a native process exits with a nonzero status
- **THEN** the runner returns its exit status and bounded output
- **AND** the calling adapter applies its own domain-specific error and CLI behavior

#### Scenario: Enforce a single native process boundary

- **WHEN** runtime source is checked in CI
- **THEN** the architecture fitness test fails if a module outside mcp_lab.process imports or invokes native process-supervision APIs
- **AND** the shared runner remains the only owner of subprocess creation, selector-based stream draining and process-group termination

#### Scenario: Unsupported process-group platform

- **WHEN** a native adapter runs on a platform without POSIX process-group and pipe-selector support
- **THEN** the shared runner returns an explicit unsupported-platform error before spawning the child
- **AND** it does not fall back to shell execution or unbounded process handling
