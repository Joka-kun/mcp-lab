# MCP Lab

MCP Lab is a self-hosted AI infrastructure and software-development platform. It gives AI assistants and coding agents one secure, coherent way to understand projects, plan and implement changes, run verified engineering workflows, and operate explicitly authorized infrastructure.

This is a **greenfield product**. The previous Home Lab/Tachyon runtime and its historical tool catalogue are reference material, not migration requirements.

## Product scope

MCP Lab has two first-class domains:

- **AI infrastructure:** Linux hosts, Docker, networks, SSH, files, storage, hardware/AI compute, diagnostics and controlled operations.
- **AI developer platform:** task/dependency management, specification-driven development, codebase intelligence, agent engineering skills, Git/GitHub, testing, CI and multi-agent workflows.

The Developer profile must include all four upstream foundations:

| Component | Owns |
|---|---|
| [Beads](https://github.com/gastownhall/beads) | Tasks, dependencies, blockers, readiness and task continuity |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec) | Requirements, change proposals, technical specifications, validation and archival |
| [Codebase Memory](https://github.com/DeusData/codebase-memory-mcp) | Repository structure, symbols, relationships, impact and index coverage |
| [Superpowers](https://github.com/obra/superpowers) | Agent-side engineering skills: investigation, planning, TDD, debugging and review |

MCP Lab integrates and manages these projects. It does not replace their native task database, specification workflow, code graph or engineering methodology.

## Current implementation truth

The repository currently contains a Docker-first hardening scaffold, a small operator CLI, secret/configuration safeguards, dependency locks and repository-contract tests. It is **not yet the finished MCP Lab product**:

- the canonical greenfield MCP Core is not implemented;
- the Developer profile and its four component installers are not implemented;
- Beads has not been initialized for this repository;
- the OpenSpec change in this branch is a proposal and has not yet been validated by the OpenSpec CLI;
- Codebase Memory has not indexed this repository;
- Superpowers has not been installed into an agent harness;
- infrastructure capabilities and clean-room product acceptance remain pending.

Earlier repository-contract CI passed on an ancestor scaffold revision. Those checks validate parts of the existing scaffold; they are not end-to-end acceptance of the new product. New greenfield commits must pass current CI before being considered verified.

The existing migration-oriented commands and documents are not a production installation path. Do not treat the current branch as a ready-to-deploy MCP Lab release.

## Architecture direction

A small canonical MCP Core + native upstream tools + isolated capability boundaries:

- the official OpenAI [tunnel-client](https://github.com/openai/tunnel-client) connects ChatGPT without exposing an inbound MCP port;
- local agents use MCP stdio; SSH stdio is the remote option;
- the Core uses the official MCP SDK and owns product-specific authorization, validation, audit, configuration and lifecycle;
- Beads, OpenSpec and Codebase Memory are invoked through their native CLIs/APIs using bounded adapters;
- Superpowers is installed as agent-side skills/plugins, not as a background service;
- no second generic MCP gateway, task database, specification engine, graph engine, message broker or service mesh is introduced by default.

See [Architecture](docs/architecture.md), [Product Vision](docs/product-vision.md), [upstream evaluation](docs/research/ready-made-components.md), and the root [ROADMAP.md](ROADMAP.md).

## Security defaults

- Least privilege; read-only capabilities by default.
- No unrestricted shell, root container or unrestricted Docker socket in MCP Core.
- Destructive operations require explicit confirmation.
- Filesystem access is scoped to an explicitly selected workspace and rejects path traversal and symlink escapes.
- SSH host keys are verified; remote operations use named, bounded operations rather than arbitrary commands.
- Secrets are isolated from source, logs, images and local-agent credentials.
- Process execution uses fixed executable paths, argv arrays, bounded timeouts and output limits.
- Completion claims require test and revision-specific evidence.

## Engineering ownership

- Beads is the task-level source of truth. `ROADMAP.md` is the milestone/status view, not a competing task tracker.
- OpenSpec is the requirements and change-history source of truth.
- Codebase Memory is an index, not a substitute for reading source; results must be tied to the exact Git revision.
- Superpowers supplies the agent methodology.
- Git is authoritative source history; GitHub provides collaboration and CI.
- MCP Lab owns integration, access control, capability lifecycle and the unified product experience.

## Roadmap and documentation

The canonical, persistent roadmap is [ROADMAP.md](ROADMAP.md). Update it after every engineering session and every request that changes the project. Planned work must never be marked complete.

The current greenfield architecture proposal is in `openspec/changes/greenfield-platform/`. It remains open until implementation and independent verification are complete.
