# ADR 0023: Use a bounded native OpenSpec lifecycle adapter

- **Status:** Accepted
- **Date:** 2026-12-05
- **Related:** ADR 0014 — MCP Lab-owned local workspace registry; ADR 0021 — shared bounded process runner

## Context

OpenSpec owns its specification schema, validation rules, delta merge and archive behavior. MCP Lab installs the official standalone binary from a pinned, checksum-verified release. Reimplementing those semantics would create a second specification engine and drift from upstream.

The product needs a safe operator interface to inspect, validate and archive changes in a workspace that the operator has explicitly registered with MCP Lab.

## Decision

1. Keep the upstream OpenSpec CLI as the only implementation of OpenSpec semantics.
2. Expose a narrow `mcp-lab openspec` CLI for list, show, strict validate and archive.
3. Require a registered workspace ID for every operation. Resolve it through the MCP Lab-owned registry and revalidate the canonical, real directory at use time; arbitrary workspace paths are not accepted.
4. Require a lowercase kebab-case item name and reject unsafe workspace, `openspec/`, changes-directory and active-change symlinks. Capture device/inode identity for the workspace and active change before binary resolution, then re-resolve and compare immediately before native launch; reject symlink or directory replacement.
5. Use the fixed pinned executable, fixed argv, explicit workspace cwd and a small environment allowlist. Never invoke a shell or accept arbitrary argument passthrough.
6. Reuse the internal `mcp_lab._process` runner for concurrent pipe draining, deadlines, output caps and process-group cleanup; return its `ProcessResult` directly. Delegate generic argv, finite-timeout, environment and output-budget validation to the shared runner. Do not duplicate subprocess supervision or result wrappers in the OpenSpec adapter.
7. Apply a 30-second default deadline, 120 seconds for archive and a 1 MB combined stdout/stderr cap.
8. Require `--confirm` before archive. Keep native validation enabled and invoke only `openspec archive <name> --yes` after the active change has been checked.
9. Do not expose `openspec init/update`, automatic change generation or binary installation/update through this adapter.

## Consequences

- MCP Lab provides a predictable native workflow without duplicating OpenSpec internals.
- OpenSpec and Codebase Memory share one workspace resolver and one bounded process lifecycle implementation.
- Archive remains an explicit mutation and can be exercised safely against a registered disposable copy in CI.
- The adapter adds no runtime dependency, daemon, container or network hop.
