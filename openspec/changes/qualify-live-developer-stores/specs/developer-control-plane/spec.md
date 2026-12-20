## ADDED Requirements

### Requirement: First live Beads store provisioning

MCP Lab SHALL provision a private embedded native Beads store on the first authorized task creation for a registered workspace without existing local or external task history.

#### Scenario: First task in a new workspace

- **WHEN** an authorized writer creates a task for a registered workspace with no Beads store
- **THEN** the Core initializes and validates the pinned native store in private state before publishing it atomically
- **AND** the task is created with the stable idempotency key without modifying the source checkout

#### Scenario: Concurrent first creation

- **WHEN** independent requests attempt to initialize the same workspace
- **THEN** the maintenance barrier and exclusive workspace gate permit at most one store publication
- **AND** a retry selects the published store or reports a bounded busy failure

#### Scenario: Read or conflicting history

- **WHEN** a caller reads an uninitialized workspace or local and external histories conflict
- **THEN** the Core does not create a store on read and refuses conflicting histories before mutation

#### Scenario: Initialization fails

- **WHEN** native initialization or validation fails before publication
- **THEN** the Core removes the unpublished stage and preserves all existing stores

### Requirement: Harness-independent workspace orientation

MCP Lab SHALL return bounded workspace orientation for any agent harness using the registered workspace identity and the caller's access profile.

#### Scenario: Full access

- **WHEN** a caller requests workspace context with a registered workspace ID
- **THEN** the response includes available metadata, Git status, project binding, OpenSpec changes, graph coverage, unfinished work, ready tasks and committed regular entry points
- **AND** entry points come from the selected Git HEAD without reading source contents or treating untracked files as instructions

#### Scenario: Restricted access

- **WHEN** a caller has restricted workspace access
- **THEN** the response preserves allowed metadata, Git, OpenSpec, graph and task summaries
- **AND** source entry points remain explicitly restricted

#### Scenario: Large or unavailable sections

- **WHEN** a section exceeds its preview budget or cannot be read
- **THEN** list previews indicate the total and whether more items exist, while Git identity remains visible for dirty trees
- **AND** unavailable sections do not disclose internal errors or imply that the underlying data is empty

### Requirement: Isolated candidate verification

MCP Lab SHALL dispatch submitted candidates through a dedicated coordinator and the Broker without granting the coordinator a Docker socket or writable source access.

#### Scenario: Candidate verification

- **WHEN** an approved profile checks a submitted patch
- **THEN** the coordinator snapshots the registered Git tree through the restricted Git boundary
- **AND** the isolated worker compares the candidate against a synthetic base containing the original tree
- **AND** the verified tree is recorded only after the configured check succeeds

#### Scenario: Deployment isolation

- **WHEN** the coordinator runs alongside Core and Broker
- **THEN** it shares the execution state and Broker socket, mounts registered projects read-only, and runs without network access or Docker socket access
