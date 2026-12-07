# host-execution-broker — Delta Specification

## ADDED Requirements

### Requirement: Mandatory hardened execution mode

MCP Lab MUST resolve container execution through one unambiguous mode
configuration and MUST NOT transition implicitly between modes. Broker
execution MUST be the default and the mode selected by the deployment
template; a missing broker socket or an unavailable broker MUST produce an
explicit failure. Direct Docker execution MUST require the explicitly
selected local development mode.

#### Scenario: Hardened deployment without a broker

- **WHEN** the Core runs in broker mode and the broker socket is missing or unreachable
- **THEN** the execution attempt fails with an explicit error
- **AND** no direct Docker execution is performed as a fallback

#### Scenario: Local development mode

- **WHEN** an operator explicitly selects the direct execution mode
- **THEN** container workers run through the local Docker backend
- **AND** hardened deployments never reach that path

### Requirement: Independent aggregate resource admission

The broker MUST enforce aggregate resource budgets independently of the
coordinator: concurrent worker count, total CPU, total memory and total PIDs.
Reservations MUST be atomic under concurrent requests, MUST be released
exactly once on completion, launch failure, cancellation and timeout, and
MUST be reconciled as orphaned after a broker restart. An over-budget request
MUST be refused without leaving intent or reservation state behind.

#### Scenario: Unbounded coordinator

- **WHEN** more workers are requested than the broker aggregate budgets allow
- **THEN** the broker refuses the excess requests with a typed admission error
- **AND** the coordinator's own admission state is irrelevant to the refusal

#### Scenario: Broker crash with held reservations

- **WHEN** the broker is killed while reservations are held
- **THEN** a restarted broker removes orphaned containers, marks the intents interrupted and clears every persisted reservation

### Requirement: Worker checkout provenance binding

The broker MUST verify that every worker checkout belongs to the registered
workspace: the checkout MUST be a standalone Git repository whose HEAD commit
exists in the registered workspace object store. The supplied workspace ID
MUST NOT alone be treated as sufficient proof, and foreign, non-repository or
symlink-substituted checkouts MUST be refused with a typed error.

#### Scenario: Foreign checkout substitution

- **WHEN** a worker request presents a checkout staged from another repository under a permitted workspace ID
- **THEN** the broker refuses the request with a binding error
- **AND** no container is launched

#### Scenario: Correctly staged checkout

- **WHEN** the checkout was staged from the registered workspace root
- **THEN** the binding check passes and execution proceeds under the normal admission path
