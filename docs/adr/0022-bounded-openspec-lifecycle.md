# ADR 0022: Bounded OpenSpec lifecycle through registered workspaces

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

OpenSpec is the authoritative specification engine for MCP Lab. It owns change discovery, schemas, strict validation, delta-spec semantics and archive transactions. MCP Lab already owns a local workspace registry and a shared bounded native-process runner. The OpenSpec adapter must use those same boundaries rather than accepting arbitrary paths or creating a second process supervisor.

Archive is destructive: it merges delta specs into live specifications and moves the active change. A simple `--yes` wrapper is not a sufficient safety boundary.

## Decision

1. Expose only fixed `list`, `show`, strict `validate` and explicitly confirmed `archive` operations through the MCP Lab CLI.
2. Require a registered `workspace_id` for every operation. Resolve it through `mcp_lab.state.resolve_workspace`; reject unknown IDs, missing roots, non-canonical paths and symlink-replaced workspace roots. Never accept an arbitrary path or scan for workspaces.
3. Execute only the checksum/receipt-verified project-local OpenSpec binary with fixed argv, an explicit cwd, a small environment allowlist with a fixed system PATH and no shell.
4. Reuse `mcp_lab._process.run_bounded_process` and its shared `ProcessResult`. Keep adapter-specific name validation, operation mapping, output budget, timeout and error translation local to OpenSpec.
5. Use a 30-second default deadline, a 120-second archive deadline and a 1 MB combined output cap. Process-group cleanup sends SIGTERM, allows a bounded grace period, then SIGKILLs survivors.
6. Require `--confirm` before archive. Invoke native `openspec archive <name> --yes` only after local target checks; keep native validation enabled and never pass `--no-validate`.
7. For every operation, validate and fingerprint the registered workspace, `openspec/`, `openspec/changes/` and optional `openspec/specs/` roots before and after binary lookup; reject symlink redirection and detect replacement by another real directory. Before archive, additionally reject non-directory workspace/change/archive/spec paths, symlinked delta entries, hard-linked source delta files and symlinked/hard-linked destination spec files. Compare all merge-target filesystem identities again before process creation.
8. Stream the delta-spec tree walk and cap it at 4,096 entries and 32 directory levels. Reject oversized trees before binary lookup or native archive; sort the bounded filesystem-identity set so repeated fingerprints are deterministic.
9. Keep OpenSpec's native schema, validation, delta merge and archive semantics authoritative. Do not expose shell passthrough, arbitrary argument forwarding, init/update or automatic change generation.

## Consequences

- OpenSpec and Codebase Memory share one registered-workspace resolver and one bounded process supervisor.
- The adapter does not introduce a second specification engine, workspace registry, process runner or runtime dependency.
- Archive remains explicit, bounded and reviewable; a missing confirmation cannot start a child process.
- CI archives only a disposable registered workspace copy and verifies that the native delta requirements were merged into the expected main spec files.
- Exact-head hosted CI, Secret Scan and scratch archive evidence are required before the adapter is marked qualified.
