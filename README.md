# MCP Lab

MCP Lab is a self-hosted AI developer and infrastructure platform. It provides one managed product surface while keeping domain logic and data ownership in mature upstream projects.

## Product domains

- **Developer Ecosystem:** Beads, OpenSpec, Codebase Memory and Superpowers.
- **Infrastructure:** scoped Linux, SSH, Docker, network, files and compute capabilities, introduced behind explicit security boundaries.

MCP Lab integrates and manages these tools. It does not create a second task database, specification engine, code graph or agent methodology.

## Current implementation truth

The greenfield branch contains a minimal first-party MCP Core using the official MCP Python SDK 2.3.0. It exposes two read-only tools:

- **lab_status** — reports Core readiness and the actual Developer profile qualification state.
- **developer_components** — reports the four upstream candidates and their qualification state.

The current greenfield implementation passes push and pull-request CI. The manifest and MCP protocol tests pass. CI downloads the pinned OpenSpec 2.3.0 standalone binary, verifies its SHA-256 and strictly validates the greenfield-platform change. It also downloads Beads 1.3.4, verifies its SHA-256 and exercises init, create, dependency gating, ready, claim and close in an isolated scratch repository. The smoke test confirms Beads does not overwrite AGENTS.md when initialized with --skip-agents. Pinned Gitleaks 8.30.1 passes blocking full-history and working-tree scans on push and pull request. Two exact historical fingerprints are allowlisted because they are Git commit identifiers, not credentials.

All four upstream components remain candidates, not active product dependencies. Beads and OpenSpec have partial CI qualification: Beads' isolated task/dependency and Dolt backup/restore lifecycle and OpenSpec's strict change validation pass. The canonical Beads workspace and remote sync, OpenSpec archive lifecycle and ARM64 execution remain open. Codebase Memory and Superpowers are still pending. The OpenAI tunnel, Docker packaging, component installers, workspace operations and infrastructure tools are not yet implemented.

Do not treat this branch as a production-ready full MCP Lab installation yet.

## Run the MCP Core locally

Requires Python 3.12 or later.

~~~sh
python -m pip install -e .
MCP_LAB_ROOT="$PWD" python -m mcp_lab.server
~~~

The server uses MCP stdio. It writes protocol messages to stdout; diagnostics use the SDK logging facilities on stderr.

## Architecture

- One small MCP Core; no generic gateway or second tool registry.
- Native upstream interfaces for Beads, OpenSpec and Codebase Memory.
- Superpowers remains an agent-side plugin/skills package, not a daemon.
- Explicitly selected workspaces; no automatic registration of historical projects.
- Read-only infrastructure operations first; privileged changes require a separate named-operation boundary and explicit confirmation.
- Docker Compose is the intended self-hosted deployment mechanism, but packaging is not yet implemented on this branch.

See docs/architecture.md, docs/product-vision.md, docs/research/ready-made-components.md and ROADMAP.md.
