## ADDED Requirements

### Requirement: Logical agent sessions on shared channels

The canonical MCP developer interface SHALL allow independent logical ownership principals using server-issued capabilities on shared authorized channels. Agent labels SHALL remain advisory, and native Beads leases, profile authorization and attempt fencing SHALL continue to apply.

#### Scenario: Independent sessions share a channel

- **WHEN** authorized clients open separate logical sessions and supply their respective capabilities
- **THEN** their ownership principals are distinct
- **AND** one session cannot use another session's attempt token to mutate its run without its capability

#### Scenario: Forged or obsolete capability

- **WHEN** a caller supplies a malformed, forged or previous-process capability
- **THEN** the requested developer operation is refused without disclosing the capability

#### Scenario: Legacy client

- **WHEN** a client invokes existing developer tools without a logical session capability
- **THEN** the previous channel principal remains in use without weakening ownership checks

#### Scenario: Concurrent calls

- **WHEN** concurrent developer calls execute on the shared server or its worker threads
- **THEN** each call observes only its own principal and the scope is reset after the call
