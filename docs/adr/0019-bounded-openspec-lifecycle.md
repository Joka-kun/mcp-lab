# ADR 0019: Use a bounded native OpenSpec lifecycle adapter

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

OpenSpec owns its specification schema, validation rules, delta merge and archive behavior. MCP Lab already installs the official standalone binary from a pinned, checksum-verified release. Reimplementing those semantics would create a second specification engine and drift from upstream.

The product needs a safe operator interface that can inspect, validate and archive changes in an explicitly selected workspace.

## Decision

1. Keep OpenSpec's native CLI as the only implementation of OpenSpec semantics.
2. Add a narrow `mcp-lab openspec` adapter for list, show, strict validate and archive.
3. Require an explicit workspace path for every operation; archive also requires `--confirm`.
4. Validate item names and archive target paths before process execution; recheck the selected workspace, `openspec/` tree and archive target with `lstat` immediately before launch, after resolving the pinned executable, so symlink replacement fails closed.
5. Use the shared internal `mcp_lab._process` runner for bounded process supervision and return its `ProcessResult` directly. Delegate generic argv, finite-timeout and output-budget validation to the runner; retain OpenSpec-specific error mapping, explicit cwd, a small environment allowlist, no shell, a 30-second default timeout, a 120-second archive timeout and a 1 MB combined output cap.
6. Keep archive validation enabled and never pass `--no-validate` from MCP Lab.
7. Do not expose arbitrary argument passthrough, `openspec init/update` or automatic change generation through the adapter.
8. Keep the upstream binary installation/activation lifecycle separate; adapter calls never download or update it.

## Consequences

- MCP Lab exposes a predictable, testable native workflow without duplicating OpenSpec internals.
- Archive is explicit and reviewable; a missing confirmation cannot start a child process.
- Other OpenSpec commands remain available through the upstream CLI but are not silently wrapped.
- CI can exercise the complete archive path in an isolated project copy without mutating the repository's active change.
