# Design: Greenfield MCP Lab Platform

## Architecture

One small MCP Core built on the official MCP SDK. It exposes MCP Lab-owned tools and delegates domain work to native upstream interfaces. No generic gateway, duplicate tool registry or central task/spec/code graph database.

## Developer Ecosystem

- Beads CLI is the default for shell-capable agents; beads-mcp is for MCP-only clients.
- OpenSpec uses its standalone CLI and agent workflows.
- Codebase Memory uses its native CLI/MCP server and owns its index store.
- Superpowers is installed into supported agent harnesses as skills/plugins.

## Execution safety

Native CLI adapters use fixed executables and operation-to-argv mappings, explicit workspace cwd, environment allowlists, bounded timeouts/output and cancellation. No arbitrary shell strings. Workspace paths are validated and symlink escapes rejected.

## Revision and concurrency

Beads owns claims and dependency readiness. Agents use isolated Git branches/worktrees. Codebase Memory results are trusted only after successful indexing for the exact Git SHA and coverage verification.

## Component lifecycle

The candidate manifest pins exact versions, architecture artifacts and SHA-256 digests. Installation verifies before activation. Updates are independent and reversible. OpenSpec is recoverable through Git; Codebase Memory is rebuildable derived state.
