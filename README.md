# MCP Lab

MCP Lab is intended to be a self-hosted platform that gives AI clients controlled access to software-development tools and infrastructure.

It combines a small MCP/control core with independently maintained upstream capabilities. The platform manages installation, configuration, access boundaries, health, updates and recovery. It does not reimplement the task tracker, specification engine, code indexer or agent methodology that it integrates.

## First-class product areas

### Developer Ecosystem

These are mandatory parts of the MCP Lab product:

- Beads — task and dependency management.
- OpenSpec — specification-driven change management.
- Codebase Memory — code intelligence and repository graph.
- Superpowers — coding-agent skills and engineering methodology.

They remain separate upstream components with different integration types. They are not four services that should be rewritten into one MCP server.

### Infrastructure

The infrastructure profile will add scoped access to Linux hosts, Docker environments, remote machines, files and network diagnostics. Read-only access is the default. Privileged and destructive operations require separate, explicit authorization.

## Current repository status

The current Draft PR #2 is a Docker-first legacy-runtime migration scaffold. It is not a completed MCP Lab product:

- runtime/server.py is absent; runtime/ currently contains a placeholder README and a dependency lock tied to the legacy import plan.
- Beads, OpenSpec, Codebase Memory and Superpowers are not installed or integrated as product components.
- The current launcher, Dockerfile, Compose file and much of the documentation still serve the legacy source-admission workflow.
- CI and secret scanning validate the scaffold, its security boundaries and migration tooling; they do not prove a working Greenfield MCP product.

Do not use the current migration branch as a friend-ready MCP installation. The historical 38-registrar, 41/42-tool and 55/56-source-parity gates are not requirements for the new product.

## Architecture and project plan

- [Product vision](docs/product-vision.md)
- [Target architecture](docs/architecture.md)
- [Architecture reassessment and decision](docs/adr/0008-greenfield-platform-architecture.md)
- [Ready-made component research](docs/research/ready-made-components.md)
- [ROADMAP](docs/roadmap.md)

Legacy migration evidence is retained for audit/history. It must not drive the new product architecture.
