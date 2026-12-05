# MCP Lab

MCP Lab is a standalone self-hosted AI developer and infrastructure platform. It replaces the previous Home Lab control plane rather than extending it, while keeping domain logic and data ownership in mature upstream projects.

## Product domains

- **Developer Ecosystem:** Beads, OpenSpec, Codebase Memory and Superpowers.
- **Infrastructure:** scoped Linux, SSH, Docker, network, files and compute capabilities, introduced behind explicit security boundaries.

MCP Lab integrates and manages these tools. It does not create a second task database, specification engine, code graph or agent methodology.

**No installed Home Lab is a product dependency or source of truth.** MCP Lab owns its installer, CLI, runtime, local configuration/state, workspace registry, component lifecycle, access policy, health, audit, backup and recovery. No Home Lab registry, AI-dev service, API, connector or daemon is contacted. Any future migration/import from an existing system is separate, optional and explicitly requested.

## Current implementation

The greenfield branch includes:

- One canonical MCP server using the official MCP Python SDK 2.3.0.
- An installed mcp-lab CLI for status, component inventory, checksum-verified component installation, Developer bootstrap, bounded OpenSpec lifecycle operations and STDIO server startup.
- A managed Codebase Memory index/receipt workflow bound to an explicit clean Git workspace, exact revision, installed binary identity and requested coverage paths.
- A project-local artifact installer that verifies pinned release SHA-256 and byte size, rejects untrusted redirects and unsafe archive members, and copies only an allowlisted executable from the archive.
- A wheel that includes the canonical component manifest and can run without a source checkout.
- An MCP Lab-owned workspace registry backed by embedded SQLite in the user's state directory.
- Explicit workspace add/list operations in both CLI and MCP. Registration stores only a canonical path and metadata; it never scans the host or reads project files.

The MCP tools are lab_status, developer_components, workspace_list, workspace_register, codebase_search and codebase_trace. A component candidate is not reported as installed or qualified merely because it has been downloaded.

The CLI provides explicit Codebase Memory index/status commands. The Core exposes only read-only Scout graph search/trace tools: each call resolves an explicitly registered workspace and verifies the exact Git revision, clean working tree, installed binary identity and requested file coverage. Search is restricted to those verified files. Trace is navigation-only; resolve source citations through codebase_search. The Core never indexes automatically and never exposes upstream maintenance or mutation tools.

The greenfield Core and workspace-registry baseline passed GitHub CI and Secret Scan; all 68 unit, CLI, workspace-state, artifact-safety, Codebase Memory and MCP integration tests passed. CI exercises MCP Lab's own bootstrap for Beads, OpenSpec and Codebase Memory, native Beads and Codebase Memory workflows, and the canonical MCP STDIO inventory. An earlier same-runner CLI benchmark recorded 90.6% lower status latency and 63.7% lower component-list latency after removing eager MCP server imports; the deeper command-scoped import changes are awaiting a fresh measurement. Native ARM64 qualification, signed-checksum verification, component activation/rollback and clean-host recovery remain open.

## Local state and workspaces

The workspace registry defaults to XDG_STATE_HOME/mcp-lab/state.sqlite3, falling back to ~/.local/state/mcp-lab/state.sqlite3. Set MCP_LAB_STATE_DIR to an absolute directory to override it. The state directory and database must be owned by the current user and have owner-only permissions (0700/0600). The embedded database stores workspace ID, display name, canonical directory path and creation timestamp only. It stores no source files, credentials or code graph.

Register workspaces explicitly:

~~~sh
mcp-lab workspace add my-project /absolute/path/to/project
mcp-lab workspace list
mcp-lab status
mcp-lab workspace add my-project /path/to/repo
mcp-lab workspace list  # copy the registered workspace ID
mcp-lab --root /path/to/mcp-lab codebase index <workspace-id> --coverage-path src/main.py
mcp-lab --root /path/to/mcp-lab codebase status <workspace-id> --coverage-path src/main.py --require-fresh
~~~

MCP Lab never automatically imports old project registrations or scans the filesystem to reconstruct them.

## Install and run

Requires Python 3.12 or later.

~~~sh
python -m pip install .
mcp-lab --version
mcp-lab status
mcp-lab components list
mcp-lab bootstrap --profile developer
mcp-lab --root /path/to/mcp-lab openspec list --workspace /path/to/project
mcp-lab --root /path/to/mcp-lab openspec validate greenfield-platform --workspace /path/to/project
mcp-lab --root /path/to/mcp-lab openspec archive completed-change --workspace /path/to/project --confirm
mcp-lab workspace add my-project /path/to/repo
mcp-lab workspace list  # copy the registered workspace ID
mcp-lab --root /path/to/mcp-lab codebase index <workspace-id> --coverage-path src/main.py
mcp-lab --root /path/to/mcp-lab codebase status <workspace-id> --coverage-path src/main.py --require-fresh
mcp-lab server run
~~~

The component bootstrap installs pinned Beads, OpenSpec and Codebase Memory candidates into project-local state after checksum verification. The OpenSpec adapter supports only fixed list/show/strict-validate/archive operations; every operation requires an explicit workspace, and archive additionally requires --confirm. Superpowers remains agent-side; it is not installed as a daemon. Installation alone does not mean a component is activated or qualified. Codebase Memory cache and index receipts remain in ignored product-local state; indexing requires a clean Git root and explicit coverage paths.

The server uses MCP stdio. Protocol messages go to stdout; diagnostics go to stderr. Docker Compose packaging, the official OpenAI tunnel integration, full component lifecycle and infrastructure tools remain in progress.

## Architecture

- One small MCP Core; no generic gateway or second tool registry.
- Native upstream interfaces for Beads, OpenSpec and Codebase Memory.
- Superpowers remains an agent-side plugin/skills package, not a daemon.
- Explicitly selected workspaces; no automatic registration of historical projects.
- No external Home Lab registry, API or project-management dependency.
- Read-only infrastructure operations first; privileged changes require a separate named-operation boundary and explicit confirmation.

See docs/architecture.md, docs/product-vision.md, docs/research/ready-made-components.md and ROADMAP.md.

## OpenSpec lifecycle

OpenSpec remains the authoritative change/specification engine. MCP Lab provides a bounded operator CLI for registered workspaces:

```sh
mcp-lab workspace add my-project /absolute/path/to/project
mcp-lab workspace list
mcp-lab --root /path/to/mcp-lab openspec list --workspace-id <workspace-id>
mcp-lab --root /path/to/mcp-lab openspec validate change-name --workspace-id <workspace-id>
mcp-lab --root /path/to/mcp-lab openspec archive change-name --workspace-id <workspace-id> --confirm
```

See [the OpenSpec adapter guide](docs/openspec.md). Archive is a native mutation and requires explicit confirmation.
