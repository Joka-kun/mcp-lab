# Design: Greenfield MCP Lab

## Replacement boundary

MCP Lab is a complete standalone replacement, not a plugin or wrapper around a previously installed system. It must bootstrap and operate with no legacy Home Lab/Hermes runtime, registry, database, host-global developer tools, state, secrets, tunnel configuration or machine-specific paths. External hosts and network devices are explicitly configured targets, never sources of product truth. Historical inventories and tool counts do not define the MCP Lab capability contract.

The MCP Lab repository, its active OpenSpec requirements, tests/CI and official upstream contracts define the product. MCP Lab owns its own project-local configuration, state, secrets, lifecycle and recovery.

## Architecture

One modular-monolith MCP Core and one operator CLI. The official OpenAI tunnel-client launches the canonical server over STDIO. Local agents use STDIO; remote agents may use SSH STDIO. Streamable HTTP is available only when needed and remains loopback-only until remote authentication and Host/Origin checks are qualified.

Developer profile tools are native executables/adapters:
- Beads 1.3.4 (embedded Dolt).
- OpenSpec 2.3.0 (standalone binary).
- Codebase Memory 0.12.1 (native C executable and its own index lifecycle).
- Superpowers 7.0.2 (agent plugin, no daemon).

No generic gateway, database, broker, duplicate indexer or custom methodology.

## Installation boundary

Core image contains only Core runtime dependencies and tunnel-client. Developer image/profile adds the three native CLIs. Superpowers is installed using the supported agent-native plugin manager and is verified separately. Infrastructure host access is provided only by a narrow optional helper.

## Security boundary

Every adapter uses fixed argv, an allowlisted executable, a bounded environment, explicit working directory, timeout and output limits. Project paths are confined to an approved root and symlink escapes are rejected. Core receives no unrestricted shell, root or Docker socket. Destructive operations require explicit confirmation and audit evidence.

## Freshness and acceptance

Codebase Memory indexes only a clean committed worktree. MCP Lab records HEAD before and after indexing and checks native index status and coverage. If HEAD or worktree state changes, the index is stale.

The supported task-completion workflow requires OpenSpec validation, Git commit, passing tests/security checks and fresh index evidence before Beads completion. CI independently validates specifications and contracts.

## Upstream versions

Exact pins and per-architecture artifact hashes are in versions/developer-ecosystem.lock.json. They are selected pins, not proof of installation or end-to-end qualification. Host-global copies do not count as MCP Lab installations; the Developer profile must provision and verify the pinned tools inside its own product boundary.
