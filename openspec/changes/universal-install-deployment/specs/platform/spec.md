# Spec Delta — platform

## ADDED Requirements

### Requirement: One-command clean-host installation

A fresh MCP Lab clone SHALL install into a working Core + Broker deployment
with a single command, on any host with a Docker Engine and Compose plugin,
without author-machine prerequisites, manual ACLs, pre-created directories or
system services.

#### Scenario: An operator installs from a clean clone

- **WHEN** the operator clones the repository and runs `./mcp-lab install`
- **THEN** the installer checks platform and Docker, writes `.env` from the
  checked-in template with detected host values, prepares the state root,
  builds the checksum-verified pinned image, starts Core and Broker, waits
  for readiness and runs a component smoke test
- **AND** the result prints the MCP client connection instructions

#### Scenario: The installer is repeated

- **WHEN** `./mcp-lab install` runs again on an installed host
- **THEN** it repairs or updates the deployment idempotently without
  destroying user state

#### Scenario: A prerequisite is missing

- **WHEN** Docker, the daemon, the Compose plugin or a writable state root is
  unavailable
- **THEN** the installer fails with a specific reason and an actionable fix
  instead of a generic error

### Requirement: Generic Core+Broker Compose deployment

The generic Compose project SHALL run the Core and the Host Execution Broker
from the same immutable image, sharing the state root at one identical
absolute host/container path, with the Broker as the only service receiving
the Docker socket.

#### Scenario: A generic host starts the deployment

- **WHEN** `docker compose up -d` runs on a host without the deployment host override
- **THEN** Core and Broker start from one image, the Broker becomes healthy
  and Core reports ready through the shared state root

#### Scenario: The machine-specific override is opted in

- **WHEN** `COMPOSE_FILE` includes `deploy/compose.minipc.yaml`
- **THEN** the override's Broker command, volumes, identity and project name
  replace the generic ones and the production stack is unchanged

### Requirement: Unified lifecycle CLI

The product SHALL expose one CLI with install, start, stop, restart, status,
doctor, update, backup, restore, logs and uninstall commands, with clear
errors, correct exit codes and idempotent re-runs.

#### Scenario: An operator updates the deployment

- **WHEN** `./mcp-lab update` runs
- **THEN** the confirmed update rehearses on disposable state, snapshots the
  registry and, for the Compose sidecar, the idle Broker SQLite database,
  recreates both from the same image and verifies identity and health,
  rolling back both states and images on failure

#### Scenario: An update cannot quiesce the Compose pair

- **WHEN** image identity, Broker health, idle admission or stopped-state checks fail
- **THEN** the update refuses unsafe state modification or automatic restore

#### Scenario: An operator removes the deployment

- **WHEN** `./mcp-lab uninstall` runs without `--purge`
- **THEN** containers are removed and the state root survives; `--purge`
  requires `--confirm` and removes the state root

### Requirement: Fresh Rust registry
The standalone installer SHALL initialize an empty schema-12 registry and maintenance lock before starting the services. It SHALL refuse to replace existing operator data.

#### Scenario: First installation
- **WHEN** a new private state directory is provisioned
- **THEN** the live observer can list empty workspaces and projects without a fixture or Python

#### Scenario: Existing state
- **WHEN** a registry or its maintenance lock is already present
- **THEN** initialization fails without overwriting existing files
