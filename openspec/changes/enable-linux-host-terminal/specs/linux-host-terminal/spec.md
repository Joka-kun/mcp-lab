## ADDED Requirements

### Requirement: User-selected Linux hosts
A full harness SHALL select an enrolled Linux account by name and invoke installed programs with structured arguments, without per-command registration or a client-supplied shell command string.

#### Scenario: An agent chooses commands from the operating system
- **WHEN** an agent selects the deployment PC or a LAN workstation
- **THEN** it can inspect that OS and invoke an installed program in a chosen directory as that user, with bounded output, exit code, cancellation and timeout

#### Scenario: Invalid host, program or access level
- **WHEN** the socket is unavailable, the program is missing or the client is read-only or project-management
- **THEN** the operation fails without a fallback host, extra permissions or silent retry

### Requirement: Privileged command authorization
The server SHALL request separate harness consent bound to the exact selected sudo operation without exposing an approval argument to the model.

#### Scenario: Authorization unavailable
- **WHEN** a client declines or cannot confirm, the command changes or OS authorization is missing
- **THEN** the privileged request fails without accepting passwords or changing OS permissions

#### Scenario: Trusted harness automation
- **WHEN** a trusted harness approves under its operator-selected policy
- **THEN** the named sudo tool can deliver the approved argument vector for noninteractive operating system authorization

### Requirement: Portable installation
The public installation SHALL support operator-defined device names and separate LAN forwards without assuming a particular machine, account, home path, or deployment override.

#### Scenario: Another operator installs from GitHub
- **WHEN** a checkout contains machine-specific Compose examples and no terminal configuration
- **THEN** the base installation exposes no devices and selects no site-specific override automatically

#### Scenario: Multiple LAN computers
- **WHEN** an operator maps multiple Unix sockets to distinct display names including non-ASCII names
- **THEN** clients can select them by display name without supplying an SSH endpoint or modifying OS-managed links

#### Scenario: Existing deployment has a different name
- **WHEN** a checkout already hosts a different Compose project and the selected project is missing
- **THEN** the updater stops before modifying the running stack and identifies the need to select the correct configuration

### Requirement: Add a device from chat with existing SSH access
A full-profile user SHALL be able to enroll a Linux account by display name and SSH destination on the installation host without a per-device service, Compose edit or server restart.

#### Scenario: An existing trusted SSH login works
- **WHEN** a full client adds a new display name and a valid SSH alias or user and host
- **THEN** the installation account verifies the pinned host and user, records the mapping privately and returns a usable target for the same terminal and sudo tools

#### Scenario: Repeated enrollment or conflict
- **WHEN** a client repeats an enrollment or reuses a name for another machine
- **THEN** the identical enrollment is idempotent and a conflicting name cannot replace an existing target

#### Scenario: Invalid or untrusted destination
- **WHEN** a destination contains command options or credentials, has an unknown host key, fails the login probe or the client lacks permission
- **THEN** MCP Lab does not record access and reports a bounded actionable failure without disclosing credentials

#### Scenario: Revoke a device
- **WHEN** the owner confirms the removal of a dynamically enrolled name
- **THEN** the device is unavailable on subsequent calls without changing remote files, SSH credentials or other devices
