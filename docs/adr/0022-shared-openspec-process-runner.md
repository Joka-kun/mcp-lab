# ADR 0022: Use the shared bounded process runner for OpenSpec

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

OpenSpec owns its specification schema, validation rules, delta merge and archive behavior. MCP Lab installs the official standalone binary from a pinned, checksum-verified release. A narrow operator interface is useful, but a second custom subprocess supervisor would duplicate the process lifecycle already used by Codebase Memory.

## Decision

1. Keep the upstream OpenSpec CLI as the only implementation of OpenSpec semantics.
2. Expose only list, show, strict validate and archive through `mcp-lab openspec`.
3. Require an explicit workspace path for every operation; archive also requires `--confirm`.
4. Validate item names and archive target paths before process execution.
5. Delegate pipe draining, deadlines, output caps and process-group cleanup to `mcp_lab._process.run_bounded_process`.
6. Keep executable selection, workspace validation, environment allowlist, timeout budget, output budget and OpenSpec-specific error mapping in the adapter.
7. Keep archive validation enabled; never pass `--no-validate`.
8. Do not expose arbitrary argument passthrough, `openspec init/update` or automatic change generation through the adapter.
9. Keep binary installation/activation separate; adapter calls never download or update OpenSpec.

## Consequences

- OpenSpec semantics remain upstream-owned.
- The adapter does not duplicate security-sensitive subprocess lifecycle code.
- Archive is explicit and reviewable; missing confirmation cannot start a child process.
- CI can exercise the full archive path in an isolated project copy without mutating the repository's active change.
