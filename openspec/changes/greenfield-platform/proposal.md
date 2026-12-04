# Change: Build the greenfield MCP Lab platform

## Why

MCP Lab is currently represented by a Docker-first migration scaffold, not by the product described in the new mission. The product must unify AI infrastructure and AI developer workflows without inheriting historical runtime structure or duplicating mature upstream capabilities.

The four mandatory Developer Ecosystem projects must be first-class, independently maintainable product components: Beads, OpenSpec, Codebase Memory and Superpowers.

## What changes

- Establish a minimal canonical MCP Core and explicit capability/security boundaries.
- Adopt native upstream CLIs/APIs and preserve component ownership.
- Add a Developer profile that installs, configures, diagnoses, updates and rolls back all four mandatory components.
- Add project-scoped infrastructure capabilities with read-only defaults and separately authorized mutations.
- Establish exact-revision Codebase Memory freshness checks.
- Connect ChatGPT through the official OpenAI tunnel-client and local agents through MCP stdio.
- Replace migration-first acceptance with clean-room product, integration, security and performance acceptance.
- Maintain a persistent root ROADMAP.md and Beads task-level source of truth.

## Non-goals

- Rebuild Beads, OpenSpec, Codebase Memory or Superpowers.
- Preserve historical 41/42-tool parity or migrate all legacy registrars.
- Add a generic MCP gateway, message broker, service mesh or separate database without a demonstrated requirement.
- Expose unrestricted shell, root or unrestricted Docker socket access.

## Acceptance

- All four upstream projects are installed and usable in the Developer profile.
- The Core exposes a coherent, authorized MCP surface to ChatGPT and local agents.
- A real MCP Lab change completes through Beads → OpenSpec → Codebase Memory → Superpowers → Git → CI → verified archive/close.
- Infrastructure operations are scoped, auditable and safely authorized.
- Clean-room installation, independent component update/rollback, backup/restore, security and performance checks have objective evidence.
