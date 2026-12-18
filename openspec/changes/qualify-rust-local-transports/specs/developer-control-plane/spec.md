## ADDED Requirements

### Requirement: Private Rust transport rehearsal

The experimental Rust Core SHALL serve Streamable HTTP only on loopback with
per-request bearer validation and SHALL apply the same operator-selected
read-only workspace scope to HTTP and the private Tunnel stdio child.

#### Scenario: An operator selects one workspace

- **WHEN** an authorized client initializes and lists tools over either transport
- **THEN** the canonical catalog is returned in its original order
- **AND** workspace discovery shows only the selected registered workspace

#### Scenario: An HTTP credential is missing or incorrect

- **WHEN** an HTTP client omits the bearer or supplies another value even for a known session
- **THEN** the server refuses the request before MCP processing

#### Scenario: A client requests another workspace or a mutation

- **WHEN** either client supplies a different workspace or names an operation outside the scoped read set
- **THEN** the call fails without disclosing other workspace records or writing state

#### Scenario: An authenticated client stalls while sending its request body

- **WHEN** a client sends an incomplete body to the local HTTP endpoint
- **THEN** the server reads at most 64 KiB with a five-second body deadline before session admission
- **AND** other clients can initialize without waiting for that body; the stalled request receives HTTP 408 and allocates no session
- **AND** the existing connection and session ceilings remain in force
