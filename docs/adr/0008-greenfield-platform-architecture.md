# ADR 0008: Greenfield AI Developer and Infrastructure Platform

- **Status:** Proposed.
- **Date:** 2026-12-04.
- **Supersedes:** ADR 0005 as the active product direction; narrows ADR 0004 to the first-party MCP Lab endpoint.
- **Decision owner:** MCP Lab operator.

## Context

The current repository branch is a Docker-first migration scaffold. It does not contain a canonical MCP server and does not integrate the four Developer Ecosystem projects as product components.

The product direction is now explicit: MCP Lab must be a self-hosted platform combining AI developer workflows and controlled infrastructure capabilities. Beads, OpenSpec, Codebase Memory and Superpowers are mandatory product components.

The four projects are not homogeneous. They provide a native CLI/database, a CLI/skills workflow, a native MCP server/code graph, and agent plugins/skills respectively. Treating all of them as daemons or rewriting their responsibilities into one MCP server would add duplication and maintenance burden.

## Decision proposed

1. Build a Greenfield MCP Lab product; legacy runtime import is not a prerequisite.
2. Keep a small first-party MCP Core and project-local control CLI.
3. Integrate Beads, OpenSpec, Codebase Memory and Superpowers through their native interfaces and lifecycle.
4. Keep each upstream tool authoritative for its own data and semantics.
5. Use the official OpenAI tunnel-client for ChatGPT connectivity.
6. Use standard MCP stdio and SSH stdio for local and remote coding agents.
7. Qualify tunnel-client multi-channel routing before deciding whether a single endpoint can expose all upstream MCP servers without a composition adapter.
8. Do not build a generic gateway. A narrow, explicit adapter is allowed only if a tested client limitation makes it necessary.
9. Use Docker Compose for initial self-hosted deployment. Do not add a database, Redis, Kubernetes, service mesh or web dashboard without measured need.
10. Start infrastructure access with read-only diagnostics and SSH. Keep host/root/Docker mutations outside Core until a separate, named-operation boundary is reviewed.
11. Do not import or register old projects automatically. Workspaces are explicitly selected and scoped.

## Consequences

- The Developer profile is a first-class product area, not an optional future experiment.
- Beads, OpenSpec, Codebase Memory and Superpowers are mandatory integration and acceptance targets.
- The Core does not implement a task database, specification engine, code graph or agent-skill framework.
- No central MCP Lab database is required for upstream state.
- The legacy 38-registrar, 41/42-tool and 55/56-source-parity gates are retired as Greenfield release criteria.
- Existing secure Docker, config and secret-handling code may be reused after review.
- Migration-only scripts, images and docs should be archived and removed from the distributable product after replacement tests pass.
- The exact tunnel/channel composition remains an explicit qualification decision, not an assumption.

## Acceptance evidence

This ADR should move from Proposed to Accepted only after:

- A real Greenfield MCP server passes MCP initialize, tools/list and tool-call tests.
- Each mandatory Developer Ecosystem component passes a real native workflow.
- MCP Lab itself is managed through Beads, OpenSpec, Codebase Memory and Superpowers.
- ChatGPT tunnel and local-agent access are verified.
- Workspace, secret and privilege boundaries pass security tests.
- Clean installation, update, backup, restore and rollback are reproducible.
