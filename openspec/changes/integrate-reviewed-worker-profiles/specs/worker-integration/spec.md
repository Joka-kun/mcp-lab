## ADDED Requirements

### Requirement: Exact reviewed worker patch collection
The system SHALL collect only existing worker patches whose exact content and review identity are verified. It SHALL reject altered, ambiguous, missing, or unreviewed patch inputs before use.

#### Scenario: Patch content differs from reviewed content
- WHEN collection encounters a patch that does not exactly match its verified reviewed identity
- THEN the system rejects the patch and does not enqueue work

### Requirement: Bounded metadata and CPU
The system SHALL enforce explicit finite metadata and CPU limits before work is accepted. It SHALL reject non-finite worker CPU limits, ignore oversized build identity data and enforce safe component versions.

#### Scenario: Submitted metadata exceeds its bound
- WHEN a worker receives a non-finite CPU budget
- THEN the system rejects the request without starting a worker

### Requirement: Truthful access profile
The system SHALL report the effective MCP access profile in lab_status and SHALL retain the existing invocation restrictions.

#### Scenario: Restricted client asks for status
- WHEN a read-only or project-management client requests lab_status
- THEN the response identifies its actual permission ceiling and write restrictions still apply

### Requirement: Safe Git operations and atomic enqueue
The system SHALL use bounded fixed Git operations, return safe bounded errors, and commit enqueue as an all-or-nothing operation. It SHALL expose no arbitrary command execution.

#### Scenario: Git validation fails before enqueue
- WHEN a bounded Git operation fails or reports invalid input
- THEN the system returns a safe failure and creates no runnable queue entry

### Requirement: Efficient durable workflow state
The system SHALL reduce redundant SQL reads and temporary files without weakening transactional consistency, cleanup, or durability.

#### Scenario: Enqueue or state update fails
- WHEN persistence fails during an enqueue or state transition
- THEN the operation leaves no partial runnable state and preserves a recoverable prior state

### Requirement: Standalone recovery
Restore SHALL lock across registry replacement and compensate completed renames after an intermediate failure.

#### Scenario: Registry is replaced
- WHEN a restore has renamed the original registry
- THEN other clients must wait for the same maintenance lock before recreating or opening the registry

### Requirement: Separate optional language profiles
The system SHALL specify optional language profiles separately from the common worker integration. Such profiles SHALL use only operator-approved images and fixed checks and SHALL NOT expand command authority.

#### Scenario: Optional profile is not enabled
- WHEN a request does not select an existing optional language profile
- THEN the common worker path operates without implicitly enabling that profile

### Requirement: One canonical MCP surface
The system SHALL expose a single canonical MCP surface for this integration and SHALL NOT add parallel aliases or alternate command-execution tools.

#### Scenario: Worker integration is exposed through MCP
- WHEN a client discovers the integration
- THEN it sees only the canonical MCP surface

### Requirement: Hermetic native qualification and gated rollback
The change SHALL be tested with hermetic `unittest`, validated through native OpenSpec, and qualified by CI against the exact reviewed tree. Rollout SHALL require confirmation after review and CI qualification, with automatic rollback on failed health checks. Documentation SHALL NOT claim checks passed without recorded results.

#### Scenario: Candidate differs from reviewed tree
- WHEN verification is run against a tree that differs from the reviewed tree
- THEN qualification is rejected and rollout remains gated
