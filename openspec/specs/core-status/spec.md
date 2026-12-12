# core-status Specification

## Purpose

Define consistent registry accounting for the shared CLI and MCP status response.

## Requirements

### Requirement: Status counts reflect a single registry snapshot

CLI and MCP status SHALL report the workspace count and the queued and running workflow counts from one SQLite snapshot, including workflows without a worker image.

#### Scenario: History includes terminal and active workflows

- **WHEN** status is requested for a registry containing workspaces and both active and terminal workflow runs
- **THEN** each counter reflects that snapshot and terminal runs do not contribute to queued or running totals

#### Scenario: Registry is unavailable

- **WHEN** the registry cannot be read
- **THEN** status reports unavailable state, zero registered workspaces and unknown queued and running counts

### Requirement: Layered host status separates host, runtime and components

The host `./mcp-lab status` SHALL report a consistent system picture that
separates the host environment, the container runtime and the developer
components, and SHALL NOT mix a missing host binary with a missing container
component.

#### Scenario: Components are installed inside the containers

- **WHEN** the deployment is running and the developer components live in the
  Core image rather than on the host
- **THEN** status reports the component inventory, qualification and integrity
  from the live container and labels the source
- **AND** `developer_profile_status` reflects the container-side inventory
  instead of degrading to partial because no host binary exists

#### Scenario: The deployment is not running

- **WHEN** no Core container is reachable
- **THEN** status reports the host environment and marks Core, Broker and MCP
  connectivity as unreachable or unknown rather than healthy

### Requirement: Honest Core and Broker reachability

Status and doctor SHALL probe Core and Broker reachability and report
`unreachable` or `unknown` when a probe fails, never a healthy status without
evidence.

#### Scenario: Core is stopped

- **WHEN** the Core service is not running or does not answer
- **THEN** status reports Core as unreachable and does not claim ready

### Requirement: Doctor explains every warning

Doctor SHALL state, for each finding, what was checked, where the check ran,
why any warning arose, whether it is a real problem, and what the operator can
do.

#### Scenario: A host binary is absent but the component is installed in the container

- **WHEN** doctor runs on a host without the component binaries
- **THEN** it explains that the component is installed container-side and that
  the host absence is not a fault
