# MCP Lab

MCP Lab is a self-hosted AI developer and infrastructure platform. It provides one managed product surface while keeping domain logic and data ownership in mature upstream projects.

## Product domains

- **Developer Ecosystem:** Beads, OpenSpec, Codebase Memory and Superpowers.
- **Infrastructure:** scoped Linux, SSH, Docker, network, files and compute capabilities, introduced behind explicit security boundaries.

MCP Lab integrates and manages these tools. It does not create a second task database, specification engine, code graph or agent methodology.

**MCP Lab is a standalone product, not an extension of an installed Home Lab.** It owns its own installer, runtime, configuration and state, workspace selection, component lifecycle, access policy, audit and recovery. No preinstalled Home Lab registry, AI-dev service, API, connector or daemon is required at runtime or during bootstrap. Existing host-management installations are not sources of truth; any future migration from them must be explicit and optional.

## Current implementation truth

The greenfield branch contains a minimal first-party MCP Core using the official MCP Python SDK 2.3.0. It exposes two read-only tools:

- **lab_status** — reports Core readiness and the actual Developer profile qualification state.
- **developer_components** — reports the four upstream candidates and their qualification state.

The current greenfield implementation passes push and pull-request CI. All 31 unit, CLI, artifact-safety and MCP integration tests pass. CI downloads the pinned OpenSpec 2.3.0 standalone binary, verifies its SHA-256 and strictly validates the greenfield-platform change. It downloads Beads 1.3.4, verifies its SHA-256 and exercises init, task/dependency lifecycle and Dolt-native backup/restore in isolated scratch repositories. The Beads fixture disables telemetry and verifies that --skip-agents preserves an existing AGENTS.md. CI uses MCP Lab's own bootstrap to install Beads, OpenSpec and Codebase Memory, then verifies the installed inventory through the canonical MCP STDIO endpoint. It also verifies Codebase Memory 0.12.1's SHA-256 and version, matches the checkout HEAD to GITHUB_SHA before a synchronous fast index and verifies that the HEAD remains unchanged and the worktree clean afterward. It checks verbose project/root Git context, metadata_match coverage, graph search and inbound trace_path, then starts the native STDIO MCP server with the restricted scout profile. The test confirms that indexing, project deletion, ADR management and trace-ingestion tools are not exposed to agents. Pinned Gitleaks 8.30.1 passes blocking full-history and working-tree scans on push and pull request. Two exact historical fingerprints are allowlisted because they are Git commit identifiers, not credentials.

Beads, OpenSpec and Codebase Memory have partial CI qualification, not full product qualification. GitHub Issues tracks MCP Lab development. Beads product qualification for ARM64 and remote sync remains open. OpenSpec's full archive lifecycle remains open. Codebase Memory's exact-revision CI indexing and per-path freshness are verified. However, v0.12.1's index_status.git.head_sha is live checkout context, not a persisted indexed snapshot SHA. MCP Lab now records its own atomic receipt with the indexed Git SHA, clean-tree state, installed CBM identity and per-path coverage. The `codebase status --require-fresh` command rejects stale evidence. A Core-level proxy that enforces the gate on every agent-facing graph call remains open, alongside signed checksum verification, ARM64 execution and rebuild/recovery. Superpowers is still pending. The project-local candidate installer now downloads pinned Beads, OpenSpec and Codebase Memory archives, verifies exact byte size and SHA-256, extracts only one allowlisted regular-file executable, and stores versioned receipts under `.state/components/`. Installation is idempotent and does not activate or qualify candidates. Signed-checksum verification, native ARM64 qualification, component activation/rollback, Docker packaging, workspace operations and infrastructure tools remain pending.

Do not treat this branch as a production-ready full MCP Lab installation yet.

## Run the MCP Core locally

Requires Python 3.12 or later.

~~~sh
python -m pip install -e .
mcp-lab status
mcp-lab components list
# Optional: download pinned developer binaries into project-local .state/components/
mcp-lab bootstrap --profile developer
# Index a selected clean Git workspace after Codebase Memory is installed.
mcp-lab --root /path/to/mcp-lab codebase index --workspace /path/to/repo --coverage-path src/main.py
mcp-lab --root /path/to/mcp-lab codebase status --workspace /path/to/repo --coverage-path src/main.py --require-fresh
mcp-lab server run
~~~

The server uses MCP stdio. It writes protocol messages to stdout; diagnostics use the SDK logging facilities on stderr. Candidate binaries, the Codebase Memory cache and index receipts are stored in the product root's ignored `.state/` directory; they are not installed globally or activated by bootstrap. Codebase Memory indexing requires a clean Git repository root and at least one explicit coverage path. The current Core does not yet proxy graph-query tools; agents using the separate scout profile must check the receipt before relying on graph evidence.

## Architecture

- One small MCP Core; no generic gateway or second tool registry.
- Native upstream interfaces for Beads, OpenSpec and Codebase Memory.
- Superpowers remains an agent-side plugin/skills package, not a daemon.
- Explicitly selected workspaces; no automatic registration of historical projects.
- Read-only infrastructure operations first; privileged changes require a separate named-operation boundary and explicit confirmation.
- Docker Compose is the intended self-hosted deployment mechanism, but packaging is not yet implemented on this branch.

See docs/architecture.md, docs/product-vision.md, docs/research/ready-made-components.md and ROADMAP.md.
