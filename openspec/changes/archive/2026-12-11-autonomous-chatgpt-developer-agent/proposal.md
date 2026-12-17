# Proposal: Autonomous ChatGPT Developer Agent

## Why

MCP Lab already pins Beads 1.3.4, OpenSpec 2.3.0, Codebase Memory 0.12.1 and Superpowers 7.0.2, but the canonical MCP server exposes only a subset of the native lifecycle. ChatGPT cannot yet create its own Beads tasks, author OpenSpec changes, load the pinned Superpowers skills or refresh a safe Codebase Memory receipt. The user must still perform orchestration manually.

The product contract is that a user gives ChatGPT a natural-language engineering request and ChatGPT independently organizes, implements, verifies and documents the work through MCP Lab. The upstream tools remain the sources of truth; MCP Lab supplies a bounded, typed control surface.

## What Changes

- Add native Beads task search, deterministic idempotent creation, CAS update and dependency operations.
- Add OpenSpec change creation, artifact read/write, instructions and validation over the existing pinned adapter.
- Expose the pinned Superpowers skill content to ChatGPT through a read-only, integrity-checked MCP surface.
- Expose Codebase Memory receipt status and exact-revision indexing for clean registered workspaces.
- Keep task state in Beads, change/spec state in OpenSpec, graph data in Codebase Memory, skills in the pinned Superpowers source, Git history in Git, and run/attempt state in SQLite.
- Add unit, native smoke and hosted MCP qualification coverage.

## Capabilities

### New Capabilities

- autonomous-chatgpt-developer-agent: ChatGPT can independently orchestrate Beads, OpenSpec, Codebase Memory and Superpowers through the canonical MCP server.

### Modified Capabilities

- developer-ecosystem: extend the bounded upstream integration contract without introducing replacement systems.

## Impact

- Extends mcp_lab.beads, mcp_lab.openspec, mcp_lab.codebase and the canonical mcp_lab.server.
- Adds a small read-only Superpowers skill-content adapter and pinned skill bundle.
- Reuses the existing workspace resolver, bounded process runner, manifest loader, native upstream CLIs and Codebase Memory receipt store.
- Does not add a second task tracker, spec engine, index engine, scheduler, database, daemon, arbitrary shell or host filesystem grants.
