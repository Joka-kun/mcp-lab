# Design: Greenfield MCP Lab

## Architecture

Use one canonical MCP Lab server (official MCP Python SDK) as the product MCP endpoint. It owns product-specific tool contracts, authorization, input validation, audit, configuration, readiness and bounded execution.

The Core invokes Beads, OpenSpec and Codebase Memory through their native CLIs/APIs. It does not duplicate their internal logic or proxy every upstream MCP tool. Superpowers is installed into supported agent harnesses as skills/plugins and is not a server.

The official OpenAI tunnel-client connects ChatGPT to the Core. Local agents use MCP stdio; remote agents use SSH stdio. No generic MCP gateway or public inbound MCP port is required by default.

## Profiles

- Core: canonical MCP server, protocol, policy, configuration, audit and tunnel integration.
- Developer: Beads, OpenSpec, Codebase Memory and Superpowers, all mandatory and lifecycle-managed.
- Infrastructure: scoped Linux, Docker, SSH, network, files, storage, hardware and compute capabilities.

The Developer tools are installed in a separate image/profile so the Core remains small.

## State ownership

- Beads: embedded Dolt state under the MCP Lab state root; serialized local writes; optional Dolt server mode only if multi-writer tests justify it.
- OpenSpec: project artifacts under openspec/, versioned in Git.
- Codebase Memory: SQLite graph/cache under .state/codebase-memory; selected workspace only; no committed graph snapshots by default.
- Superpowers: pinned upstream skills/plugin revision per supported agent.
- MCP Lab: project-local configuration/state and isolated secrets.

## Execution and security

The adapter runner accepts only a named operation and structured arguments. It resolves a fixed executable, validates every argument, pins cwd to the selected workspace, supplies an allowlisted environment, and enforces timeouts, output limits and cancellation. No arbitrary shell strings.

Read-only operations are the default. Destructive or privileged infrastructure operations require a separate named helper and explicit confirmation. The Core receives no unrestricted Docker socket, root privilege, host networking or broad host mounts.

## Revision and concurrency

Beads owns claims and dependency readiness. Agents use isolated Git branches/worktrees. Codebase Memory must complete a fresh index for the exact Git revision before graph results are trusted; status and coverage are then checked. Worktree indexing is explicit. OpenSpec change folders have unique ownership and are archived only after verification.

## Component lifecycle

A version manifest pins each upstream release, architecture asset, checksum source, license and verification contract. Installation verifies artifacts before activation. Updates are independent, side-by-side and reversible. Backups cover Beads and MCP Lab state; OpenSpec is recoverable through Git; Codebase Memory is a rebuildable derived index.

## Rejected alternatives

- A new task database, spec engine, code graph or skills framework.
- A custom generic MCP gateway or second registry.
- MCPHub/ContextForge/agentgateway as default single-operator control planes.
- Permanent services for CLI/skill components that do not require them.
