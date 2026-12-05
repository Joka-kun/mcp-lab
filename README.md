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
- An installed mcp-lab CLI for status, component inventory, checksum-verified component installation, Developer bootstrap and STDIO server startup.
- A managed Codebase Memory index/receipt workflow bound to an explicit clean Git workspace, exact revision, installed binary identity and requested coverage paths.
- A project-local artifact installer that verifies pinned release SHA-256 and byte size, rejects untrusted redirects and unsafe archive members, and copies only an allowlisted executable from the archive.
- A wheel that includes the canonical component manifest and can run without a source checkout.
- An MCP Lab-owned workspace registry backed by embedded SQLite in the user's state directory.
- Explicit workspace add/list operations in both CLI and MCP. Registration stores only a canonical path and metadata; it never scans the host or reads project files.

The MCP tools are lab_status, developer_components, workspace_list, workspace_register, codebase_search, codebase_trace, codebase_snippet and codebase_file_outline. A component candidate is not reported as installed or qualified merely because it has been downloaded.

The CLI also provides codebase index/status commands. They accept only an ID returned by the workspace registry, revalidate its canonical path at execution time, and require a clean Git workspace plus explicit coverage paths. Status fails closed when the current revision, binary identity or requested coverage no longer matches the MCP Lab-owned receipt. All agent-facing graph calls now pass through MCP Core. The Core checks the receipt and Git SHA before querying, uses only the read-only scout profile, and verifies every returned source path against receipt coverage and upstream metadata before exposing evidence. Unverified results fail closed; indexing and maintenance remain explicit local CLI operations.

The greenfield Core plus workspace-registry revision `317c854e67f259d022ca94ba6fc1f8aa423a3da59b9390dab2306430f89f7c70` passes GitHub CI and secret scanning. All 68 unit, CLI, workspace-state, artifact-safety, Codebase Memory and MCP integration tests pass. CI exercises MCP Lab's own bootstrap for Beads, OpenSpec and Codebase Memory, native Beads and Codebase Memory workflows, and the canonical MCP STDIO inventory. CLI startup/import overhead has been reduced in a separate optimization PR; its CI measurements show 88.2% lower status latency and 56.7% lower component-list latency. Native ARM64 qualification, signed-checksum verification, component activation/rollback and clean-host recovery remain open.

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
mcp-lab workspace add my-project /path/to/repo
mcp-lab workspace list  # copy the registered workspace ID
mcp-lab --root /path/to/mcp-lab codebase index <workspace-id> --coverage-path src/main.py
mcp-lab --root /path/to/mcp-lab codebase status <workspace-id> --coverage-path src/main.py --require-fresh
mcp-lab server run
~~~

The component bootstrap installs pinned Beads, OpenSpec and Codebase Memory candidates into project-local state after checksum verification. Superpowers remains agent-side; it is not installed as a daemon. Installation alone does not mean a component is activated or qualified. Codebase Memory cache and index receipts remain in ignored product-local state; indexing requires a clean Git root and explicit coverage paths.

The server uses MCP stdio. Protocol messages go to stdout; diagnostics go to stderr. Docker Compose packaging, the official OpenAI tunnel integration, full component lifecycle and infrastructure tools remain in progress.

## Architecture

- One small MCP Core; no generic gateway or second tool registry.
- Native upstream interfaces for Beads, OpenSpec and Codebase Memory.
- Superpowers remains an agent-side plugin/skills package, not a daemon.
- Explicitly selected workspaces; no automatic registration of historical projects.
- No external Home Lab registry, API or project-management dependency.
- Read-only infrastructure operations first; privileged changes require a separate named-operation boundary and explicit confirmation.

See docs/architecture.md, docs/product-vision.md, docs/research/ready-made-components.md and ROADMAP.md.
