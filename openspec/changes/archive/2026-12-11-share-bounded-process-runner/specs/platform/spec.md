# Bounded Native Adapter Specification

## ADDED Requirements

### Requirement: Shared bounded native process supervision

MCP Lab MUST supervise trusted upstream CLI processes with a finite execution deadline, bounded captured output and complete process-group cleanup. The shared mechanism MUST NOT accept arbitrary shell command strings or own adapter-specific workspace and permission policy.

#### Scenario: Native process completes

- **WHEN** an adapter invokes a trusted executable with a fixed argument vector, explicit working directory and environment
- **THEN** MCP Lab captures stdout and stderr concurrently
- **AND** returns the native exit status and output to the calling adapter

#### Scenario: Native process exceeds its deadline

- **WHEN** the process or a descendant keeps the operation alive beyond its deadline
- **THEN** MCP Lab terminates the process group
- **AND** reaps the original process
- **AND** returns a bounded timeout error to the adapter

#### Scenario: Native process exceeds an output budget

- **WHEN** stdout, stderr or their combined size exceeds the configured output budget
- **THEN** MCP Lab terminates the process group
- **AND** returns a bounded output-limit error
- **AND** does not continue buffering unbounded output

#### Scenario: Invalid process request

- **WHEN** an adapter supplies an invalid argv, environment or output budget
- **THEN** MCP Lab rejects the request before starting a child process
- **AND** no shell is invoked

#### Scenario: Original process exits before a descendant

- **WHEN** the original process exits but a descendant remains in its process group
- **THEN** MCP Lab terminates the remaining descendant before returning
- **AND** the descendant cannot continue background work after the adapter operation completes
