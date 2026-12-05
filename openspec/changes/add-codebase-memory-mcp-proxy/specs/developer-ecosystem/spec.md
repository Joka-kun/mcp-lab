# Developer Ecosystem Specification

## ADDED Requirements

### Requirement: Freshness-gated Codebase Memory graph access

MCP Lab MUST mediate agent-facing Codebase Memory graph queries through the canonical MCP Core and verify the MCP Lab-owned index receipt before invoking the native graph operation.

#### Scenario: Query a fresh registered workspace

- **WHEN** an agent calls graph search or path tracing with a registered workspace ID whose receipt matches the canonical root, clean Git state, current Git SHA and installed Codebase Memory identity
- **THEN** MCP Lab invokes the fixed native operation through the read-only scout profile
- **AND** returns the result with workspace ID, indexed Git SHA and receipt timestamp

#### Scenario: Query a stale or dirty workspace

- **WHEN** the workspace is dirty, its Git SHA changed, its canonical path changed, the receipt is missing, or the installed component identity no longer matches
- **THEN** MCP Lab rejects the graph query before starting Codebase Memory
- **AND** reports explicit freshness reasons
- **AND** does not automatically reindex or weaken the gate

#### Scenario: Use an unregistered workspace

- **WHEN** an agent supplies an unknown workspace ID
- **THEN** MCP Lab rejects the request without scanning or registering a filesystem path

#### Scenario: Request a graph operation outside the read-only proxy

- **WHEN** an agent attempts a maintenance, delete, ingestion or arbitrary upstream tool operation
- **THEN** the Core does not expose or forward that operation

#### Scenario: Bound graph query parameters

- **WHEN** an agent supplies an empty/oversized query, invalid direction, or out-of-range depth/limit
- **THEN** MCP Lab rejects the request before starting the native process
