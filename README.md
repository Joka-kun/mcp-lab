# MCP Lab

MCP Lab is a self-hosted AI infrastructure and software-development platform. It gives AI assistants and coding agents one secure, auditable way to understand software projects and operate explicitly authorized infrastructure.

## One product, two domains

- **AI infrastructure:** Linux hosts, Docker, SSH, networks, scoped files, storage, hardware and local AI compute.
- **AI developer platform:** task/dependency management, specification-driven development, codebase intelligence, agent engineering skills, Git/GitHub, testing and multi-agent workflows.

## Mandatory Developer Ecosystem

The official Developer profile includes all four upstream projects as first-class components:

| Component | Owns |
|---|---|
| [Beads](https://github.com/gastownhall/beads) | Engineering tasks, dependencies, blockers and readiness |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec) | Requirements, specifications, change proposals, validation and archive |
| [Codebase Memory](https://github.com/DeusData/codebase-memory-mcp) | Repository indexing, code graph and structural queries |
| [Superpowers](https://github.com/obra/superpowers) | Agent-side engineering skills and methodology |

MCP Lab integrates and manages these projects; it does not replace them with competing task, specification, code-index or skill systems.

## Architecture

The target is a small canonical MCP Core with in-process capability packs, thin adapters to mature upstream tools, and explicit security boundaries. ChatGPT uses the official OpenAI tunnel-client; local agents use STDIO. Other MCP transports are enabled only when their authentication boundary is qualified.

## Current status

**Architecture reset in progress.**

The repository has a Docker-first operator/deployment scaffold and an SDK v2.3.0 compatibility probe. The canonical MCP Core, the production Developer profile, and the persistent Beads task store are not yet implemented or qualified. Do not treat the current scaffold as a production-ready MCP installation.

The new greenfield work is isolated on `feat/greenfield-platform`. The previous migration-focused branch and its evidence are retained as historical reference; the 38 legacy registrars and 41/42-tool catalogue are not product requirements.

## Project references

- [Product vision](docs/product-vision.md)
- [Architecture](docs/architecture.md)
- [Developer Ecosystem](docs/developer-ecosystem.md)
- [Architectural decisions](docs/adr/)
- [Research and build-vs-adopt review](docs/research/ready-made-components.md)
- [Roadmap](ROADMAP.md)
- [OpenSpec change](openspec/changes/greenfield-mcp-lab-platform/)

No production host, tunnel, router, service or credential has been changed as part of this architecture reset.
