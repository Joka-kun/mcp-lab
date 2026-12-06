# Delta: developer-ecosystem

## ADDED Requirements

### Requirement: Immutable build identity

MCP Lab SHALL report the identity of the build actually running — the Git
SHA stamped at build time, the product version, the MCP contract version,
the SQLite schema version and the Docker image identity when reliably
available — without resolving a Git subprocess on every status request and
without inferring the installed build from the HEAD of an arbitrary
checkout.

#### Scenario: The operator checks the running build

- **WHEN** a status or diagnostic request asks for the build identity
- **THEN** MCP Lab reports the stamped identity fields, or an explicit
  unknown marker when the build was not stamped
- **AND** no Git subprocess is spawned for the lightweight status snapshot

#### Scenario: A checkout differs from the installed build

- **WHEN** an operator diagnostic compares the checkout HEAD against the
  stamped build identity
- **THEN** MCP Lab reports the drift explicitly instead of substituting the
  checkout HEAD for the installed build identity