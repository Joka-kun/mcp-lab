# ADR 0020: Use a bounded native OpenSpec lifecycle adapter

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

OpenSpec owns its specification schema, validation rules, delta merge and archive behavior. MCP Lab already installs the official standalone binary from a pinned, checksum-verified release. Reimplementing those semantics would create a second specification engine and drift from upstream.

The product needs a safe operator interface that can inspect, validate and archive changes in an explicitly selected workspace.

## Decision

1. Keep OpenSpec's native CLI as the only implementation of OpenSpec semantics.
2. Add a narrow `mcp-lab openspec` adapter for list, show, strict validate and archive.
3. Require a registered workspace ID for every operation; raw filesystem paths are not accepted. Archive also requires `--confirm`.
4. Resolve the registered ID through the shared `mcp_lab.state.resolve_workspace` boundary; revalidate the canonical non-symlink workspace root and archive target immediately before process execution.
5. Use fixed argv, explicit cwd, a small environment allowlist, no shell and the shared `mcp_lab._process` runner for bounded time/output and process-group termination.
6. Keep archive validation enabled and never pass `--no-validate` from MCP Lab.
7. Do not expose arbitrary argument passthrough, `openspec init/update` or automatic change generation through the adapter.
8. Keep the upstream binary installation/activation lifecycle separate; adapter calls never download or update it.

## Consequences

- MCP Lab exposes a predictable, testable native workflow without duplicating OpenSpec internals.
- Archive is explicit and reviewable; a missing confirmation cannot start a child process.
- OpenSpec and Codebase Memory share one process-supervision implementation, including a bounded graceful-shutdown period.
- Other OpenSpec commands remain available through the upstream CLI but are not silently wrapped.
- CI can exercise the complete archive path in an isolated project copy without mutating the repository's active change.
