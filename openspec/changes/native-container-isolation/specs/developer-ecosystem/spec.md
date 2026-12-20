## ADDED Requirements

### Requirement: Opt-in native container isolation

MCP Lab SHALL provide an operator-selected container profile for native developer tools that retains a read-only root filesystem, drops container capabilities, denies network access and confines native operations to their selected workspace or private temporary state. The default deployment SHALL retain its existing restrictions.

#### Scenario: Qualify native tools
- **WHEN** an operator explicitly selects the profile on a supported Linux host
- **THEN** synthetic Beads, Git and OpenSpec operations succeed within their bounded sandboxes
- **AND** the qualification verifies the profile on the target host before production use

#### Scenario: Profile unavailable
- **WHEN** the selected host lacks the required AppArmor or seccomp policy
- **THEN** deployment fails closed
- **AND** no automatic relaxation of the default profile occurs
