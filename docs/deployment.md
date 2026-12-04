# Docker-first deployment

## Status

MCP Lab is a standalone replacement product. Its installation and operation must not require the previously installed Home Lab/Hermes system, its runtime, service registry, configuration, secrets, project inventory, tunnel or globally installed developer tools.

The current repository contains a qualified first Core slice, not yet the complete replacement:

- The canonical MCP Core exposes two read-only tools: `health` and `capabilities`.
- Core uses MCP Python SDK 2.3.0 and STDIO.
- The runtime image contains the official OpenAI tunnel-client 0.0.20, pinned by architecture-specific SHA-256. Version 0.0.22 is a candidate, not the current image baseline.
- The image runs unprivileged, removes pip/ensurepip from the final image and uses a default-deny exact-file Docker build context.
- Latest verified baseline: CI #585 and Secret Scan #940 passed on commit `1a80af0`. CI verified 118 unit tests (115 passed, 3 skipped), 16 MCP SDK 1.30.0 compatibility STDIO tests, 6 SDK 2.3.0 Core contract tests, OpenSpec validation, real STDIO discovery, Docker build/smoke tests and Compose credential/mount isolation. The measured runtime image was 68,579,408 bytes and the build context 87.65 kB. Follow-up documentation corrections and a documentation regression test are pending a fresh CI run.

The Developer profile installer, Infrastructure capabilities, complete authorization/audit model, guided clean-room installation, independent update/backup/restore/rollback and full replacement acceptance remain incomplete. No production cutover is claimed.

## Host prerequisites

- Supported Linux host.
- Docker Engine.
- Docker Compose plugin v2.
- A normal non-root operator with permission to access Docker.

MCP Lab does not require host Python, uv, Gitleaks, tunnel-client, systemd services, a pre-existing MCP runtime, a host project registry or a globally installed Developer toolchain. The launcher refuses root/sudo execution and does not silently escalate privileges.

## Project-local deployment boundary

Run MCP Lab from its checkout. The POSIX launcher resolves the project root from its own location and scopes the Compose project and image tag to that checkout. Different checkouts can coexist without fixed container names or global Compose operations.

Current project-local paths:

| Path | Purpose |
|---|---|
| `.state/config.json` | MCP Lab configuration, tunnel ID reference and selected server argv |
| `.state/home/` | Container HOME |
| `.state/config/`, `.state/data/`, `.state/state/` | Container XDG configuration and state |
| `.state/logs/` | Project-local application logs |
| `.secrets/runtime-api-key` | Operator-supplied OpenAI Runtime API Key; file mode 0600 |
| `.secrets/server.env` | Server-only environment values; file mode 0600 |
| `.secrets/server/` | Server-only file credentials; directory mode 0700 |

All paths are relative to the selected MCP Lab checkout. No host HOME, host `~/.config`, host virtual environment or host systemd unit is used. MCP Lab does not import old system configuration or secrets; the operator supplies credentials for the new installation.

## Current Compose service boundaries

The active Compose file contains exactly three services:

| Service | Purpose | Writable project mounts | Secret boundary |
|---|---|---|---|
| `cli` | One-shot operator commands | `.state`, `.secrets` | Receives Runtime API Key file reference and server env |
| `tunnel` | Long-running official OpenAI tunnel-client | `.state` | `.secrets` mounted read-only; server env injected |
| `agent` | Ephemeral MCP STDIO server for local agents and verification | `.state` | Receives server env and read-only `.secrets/server/`; never receives OpenAI Runtime API Key |

All services use a read-only container root filesystem, dropped Linux capabilities, `no-new-privileges`, a non-root UID/GID and bounded tmpfs. There are no published ports, host networking, privileged containers, host-home mounts or Docker socket mounts. Bind mounts explicitly disable automatic host-path creation.

There are no `migrator`, `stager`, maintenance or candidate services/images in the active product architecture.

## Current commands

The commands below reflect the current launcher, not the future guided installer:

~~~sh
# Help works before Docker checks and does not create project state.
./bin/mcp-lab --help

# Build the project-tagged Core runtime image; does not start services.
./bin/mcp-lab install

# Configure this installation with the operator's own tunnel.
./bin/mcp-lab setup --tunnel-id tunnel_...

# Inspect project-local state/configuration.
./bin/mcp-lab status
./bin/mcp-lab config show
./bin/mcp-lab config validate

# Verify MCP initialize/tools/list over STDIO without calling tools.
./bin/mcp-lab verify

# Start the canonical MCP server for a local STDIO client.
./bin/mcp-lab server run

# Diagnose and manage this installation's own tunnel.
./bin/mcp-lab tunnel doctor
./bin/mcp-lab tunnel start
./bin/mcp-lab tunnel status
./bin/mcp-lab tunnel logs
./bin/mcp-lab tunnel stop

# Generate a standard local or SSH-based agent configuration.
./bin/mcp-lab agent config
~~~

`install` currently builds the pinned Core image only. It does not yet install a selected Core/Developer/Infrastructure/Full profile, perform a guided first-run flow, provision all upstream tools, or qualify the complete replacement. The target `install --profile ...` and top-level `doctor` lifecycle are future product work, not implemented commands.

## Image and dependency boundary

- Python 3.12.16 slim Bookworm is pinned by its multi-architecture image digest.
- MCP Python SDK 2.3.0 is the single direct Python runtime dependency; the 30-package transitive closure is SHA-256 locked.
- Official OpenAI tunnel-client 0.0.20 is downloaded with per-architecture SHA-256 verification.
- uv is a CI-only lock-generation tool; it is not installed on operator hosts or copied into the runtime image.
- Gitleaks runs as a separately pinned CI Secret Scan action; it is not a Core binary or runtime dependency.
- The final image contains no pip module, pip launchers or ensurepip.
- The default Core image does not contain Beads, OpenSpec, Codebase Memory or Superpowers. Those belong to the independently versioned Developer profile and must not inflate Core.

The Dockerfile selects the correct tunnel-client artifact for amd64/arm64 and CI verifies wheel availability for both architectures. Full arm64 runtime-image smoke acceptance remains open.

## Clean-room replacement acceptance

The product is not a complete replacement until it passes on a clean supported Linux environment with no previous MCP/Home Lab installation:

1. Clone MCP Lab into an arbitrary user-selected project directory.
2. Install the Core image using only Docker/Compose and repository-pinned artifacts.
3. Create fresh project-local state and secrets with restrictive permissions.
4. Start and verify the Core over MCP STDIO without any tunnel credential.
5. Configure the operator's own OpenAI tunnel separately and verify ChatGPT connectivity.
6. Install the Developer profile from MCP Lab's own pinned artifacts; exercise real Beads, OpenSpec, Codebase Memory and Superpowers workflows.
7. Enable only explicitly granted Infrastructure capabilities and verify negative authorization cases.
8. Test independent component updates, backup, restore and rollback.
9. Measure startup, RSS, CPU, MCP latency, image size and representative indexing time.

The acceptance oracle is the MCP Lab OpenSpec contract, its own tests/CI, and official upstream behavior. Legacy tool counts, source hashes, project registrations and host-global installations are not acceptance criteria.

## Security and operations

- Keep credentials out of Git, Docker build context, image layers, process arguments and logs.
- Keep the OpenAI Runtime API Key separate from server-only credentials.
- Require explicit operator confirmation before destructive or externally visible actions.
- Do not use unrestricted shell, root or unrestricted Docker socket access in Core.
- External hosts, routers and network devices are targets configured by the operator; MCP Lab does not infer or inherit their identities or credentials.
- Backup/restore must preserve only MCP Lab-owned configuration, Beads/OpenSpec state and verified component data. Do not copy opaque state from a previous installation.

See [product vision](product-vision.md), [architecture](architecture.md), [secrets model](secrets.md) and the root [ROADMAP](../ROADMAP.md).
