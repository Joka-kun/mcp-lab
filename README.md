# MCP Lab

MCP Lab is a standalone self-hosted AI developer and infrastructure platform. It replaces the previous Home Lab control plane rather than extending it, while keeping domain logic and data ownership in mature upstream projects.

## Product domains

- **Developer Ecosystem:** Beads, OpenSpec, Codebase Memory and Superpowers.
- **Infrastructure:** scoped Linux, SSH, Docker, network, files and compute capabilities, introduced behind explicit security boundaries.

MCP Lab integrates and manages these tools. It does not create a second task database, specification engine, code graph or agent methodology.

**No installed Home Lab is a product dependency or source of truth.** MCP Lab owns its installer, CLI, runtime, local configuration/state, workspace registry, component lifecycle, access policy, health, audit, backup and recovery. No Home Lab registry, AI-dev service, API, connector or daemon is contacted. Any future migration/import from an existing system is separate, optional and explicitly requested.

## Current implementation

MCP Lab includes:

- One canonical MCP server using the official MCP Python SDK 2.3.0.
- An installed mcp-lab CLI for status, component inventory, checksum-verified component installation, Developer bootstrap and STDIO server startup.
- A managed Codebase Memory index/receipt workflow bound to an explicit clean Git workspace, exact revision, installed binary identity and requested coverage paths.
- A project-local artifact installer that verifies pinned release SHA-256 and byte size, rejects untrusted redirects and unsafe archive members, and copies only an allowlisted executable from the archive.
- A wheel that includes the canonical component manifest and can run without a source checkout.
- An MCP Lab-owned workspace registry backed by embedded SQLite in the user's state directory.
- Explicit workspace add/list operations in both CLI and MCP. Registration stores only a canonical path and metadata; it never scans the host or reads project files.
- A bounded native OpenSpec CLI for list/show/strict validation and confirmed archive, scoped to registered workspace IDs and reusing the shared process runner.

The MCP tools are lab_status, developer_components, workspace_list, workspace_register, codebase_search and codebase_trace. GitHub Issues tracks MCP Lab development.

Routine `mcp-lab status`, MCP `lab_status` and MCP `developer_components` use a reduced-assurance inventory: the installation receipt and binary metadata are checked, but the full installed-binary SHA-256 calculation is skipped. These responses explicitly report `component_integrity_status: "not_checked"` and `integrity_verified: false`; they do not prove the executable contents are intact. Use `mcp-lab components list` or the Codebase Memory verified-evidence path when full SHA-256 verification is required. A component candidate is not reported as installed or qualified merely because it has been downloaded.

The CLI provides explicit Codebase Memory index/status commands. The Core exposes only read-only Scout graph search/trace tools: each call resolves an explicitly registered workspace and verifies the exact Git revision, clean working tree, installed binary identity and requested file coverage. Search is restricted to those verified files. Trace is navigation-only; resolve source citations through codebase_search. The Core never indexes automatically and never exposes upstream maintenance or mutation tools.

The CLI also provides bounded OpenSpec list/show/strict-validate/archive operations. Every operation requires a registered workspace ID; archive additionally requires `--confirm`. OpenSpec remains the specification engine, while MCP Lab reuses its shared workspace resolver and bounded native-process runner.

The greenfield Core and workspace-registry baseline passed GitHub CI and Secret Scan; all 68 unit, CLI, workspace-state, artifact-safety, Codebase Memory and MCP integration tests passed. CI exercises MCP Lab's own bootstrap for Beads, OpenSpec and Codebase Memory, native Beads and Codebase Memory workflows, and the canonical MCP STDIO inventory. An earlier same-runner CLI benchmark recorded 90.6% lower status latency and 63.7% lower component-list latency after removing eager MCP server imports; the deeper command-scoped import changes are awaiting a fresh measurement. Native ARM64 qualification, signed-checksum verification, component activation/rollback and clean-host recovery remain open.

## Local state and workspaces

The workspace registry defaults to XDG_STATE_HOME/mcp-lab/state.sqlite3, falling back to ~/.local/state/mcp-lab/state.sqlite3. Set MCP_LAB_STATE_DIR to an absolute directory to override it. The state directory and database must be owned by the current user and have owner-only permissions (0700/0600). The embedded database stores workspace ID, display name, canonical directory path and creation timestamp only. It stores no source files, credentials or code graph.

Register workspaces explicitly:

~~~sh
mcp-lab workspace add my-project /absolute/path/to/project
mcp-lab workspace list  # copy the registered workspace ID
mcp-lab status
mcp-lab --root /path/to/mcp-lab codebase index <workspace-id> --coverage-path src/main.py
mcp-lab --root /path/to/mcp-lab codebase status <workspace-id> --coverage-path src/main.py --require-fresh
mcp-lab --root /path/to/mcp-lab openspec list --workspace-id <workspace-id>
mcp-lab --root /path/to/mcp-lab openspec show greenfield-platform --workspace-id <workspace-id>
mcp-lab --root /path/to/mcp-lab openspec validate greenfield-platform --workspace-id <workspace-id>
mcp-lab --root /path/to/mcp-lab openspec archive completed-change --workspace-id <workspace-id> --confirm
~~~

MCP Lab never automatically imports old project registrations or scans the filesystem to reconstruct them.

## Install and run

Source installation requires Python 3.12 or 3.13 and uv 0.10.0. Use the checked-in dependency lock to reproduce the runtime.

~~~sh
uv sync --locked --no-dev
. .venv/bin/activate
mcp-lab --version
mcp-lab status
mcp-lab components list
mcp-lab bootstrap --profile developer
mcp-lab workspace add my-project /path/to/repo
mcp-lab workspace list  # copy the registered workspace ID
mcp-lab --root /path/to/mcp-lab codebase index <workspace-id> --coverage-path src/main.py
mcp-lab --root /path/to/mcp-lab codebase status <workspace-id> --coverage-path src/main.py --require-fresh
mcp-lab server run
~~~

The component bootstrap installs pinned Beads, OpenSpec and Codebase Memory candidates into project-local state after checksum verification. Superpowers remains agent-side; it is not installed as a daemon. Installation alone does not mean a component is activated or qualified. Codebase Memory cache and index receipts remain in ignored product-local state; indexing requires a clean Git root and explicit coverage paths.

The server uses MCP stdio. Protocol messages go to stdout and diagnostics go to stderr.

### Isolated Docker Compose runtime

~~~sh
docker compose build mcp
docker compose run --rm -T mcp status
docker compose run --rm -T mcp server run
~~~

Use the last command as the MCP client's stdio transport. The container runs as UID 65532 with a read-only filesystem, a dedicated state volume, no network and no exposed ports. The default profile can report status and persist the registry without any external service. Native components and repository mounts require an explicit operator configuration. The source-install route above supports component installation and local workspaces.

## Architecture

- One small MCP Core; no generic gateway or second tool registry.
- Native upstream interfaces for Beads, OpenSpec and Codebase Memory.
- One shared bounded process runner and registered-workspace resolver for native adapters.
- Superpowers remains an agent-side plugin/skills package, not a daemon.
- Explicitly selected workspaces; no automatic registration of historical projects.
- No external Home Lab registry, API or project-management dependency.
- Read-only infrastructure operations first; privileged changes require a separate named-operation boundary and explicit confirmation.

See docs/architecture.md, docs/openspec.md, docs/product-vision.md, docs/research/ready-made-components.md and ROADMAP.md.
