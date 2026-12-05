# Design: Bounded OpenSpec lifecycle adapter

## Context

OpenSpec 2.3.0 is installed as a standalone pinned binary under MCP Lab's project-local component state. It owns change discovery, schema validation, delta-spec semantics and archive transactions. MCP Lab should only supervise this binary; it must not reproduce the specification engine.

MCP Lab already owns a small workspace registry. Every file/process adapter must resolve a registered workspace ID and reject a root that has changed since registration.

## Goals

- Expose read-only list/show/strict-validate operations through the installed MCP Lab CLI.
- Expose archive only with a registered workspace ID and explicit operator confirmation.
- Keep process execution bounded and isolated.
- Reuse one canonical workspace resolver and one process-supervision primitive.
- Prove archive behavior in a disposable copy, not the active repository.

## Non-goals

- Reimplementing OpenSpec schema parsing, validation, delta merging or archive rollback.
- Arbitrary CLI argument passthrough or shell execution.
- Automatic `openspec init`, `openspec update`, change generation or agent-skill installation.
- Automatically installing/updating the OpenSpec binary during a lifecycle operation.
- Accepting unregistered filesystem paths as workspace selectors.

## Technical approach

- Resolve the registered workspace ID through `mcp_lab.state.resolve_workspace`; verify the canonical root and real `openspec/` directory.
- Resolve the installed binary through the existing checksum/receipt verifier.
- Construct a fixed argument vector for each supported operation.
- Validate item names as lowercase kebab-case; for archive, also require an existing non-symlink active change directory.
- Use stdin=DEVNULL, a minimal environment with fixed system PATH, no shell, a 30-second default timeout, a 120-second archive timeout and a 1 MB combined output cap.
- Delegate concurrent stdout/stderr draining, deadlines, output bounds and process-group cleanup to `mcp_lab._process.run_bounded_process`.
- Preserve native exit status and output.
- Require `--confirm` before invoking native archive with `--yes`; always retain native validation.
- Stream archive delta-tree inspection, reject more than 4,096 entries or 32 directory levels, and sort the bounded filesystem-identity snapshot for deterministic comparison.
- In CI, list/show/validate the actual active change through a temporary registered workspace and archive a copied fixture through a second disposable registered workspace.

## Security and failure behavior

Unknown workspace IDs, replaced/symlinked workspace roots, missing OpenSpec directories, invalid names, symlinked archive targets, hard-linked source/destination spec files and missing confirmation are rejected before process execution. Before every operation, MCP Lab fingerprints the registered workspace plus the `openspec/changes/` and optional `openspec/specs/` roots and compares them after binary lookup. Archive additionally fingerprints the active change, delta sources and merge targets; its delta-tree walk is streaming and bounded to 4,096 entries and 32 directory levels, with oversized trees rejected before binary lookup. A missing or invalid installed-binary receipt fails closed. Timeouts and output overflow terminate the entire process group. Native validation errors are returned without attempting a fallback or bypass.

## Trade-offs

- The adapter intentionally exposes fewer options than upstream. This keeps the product surface reviewable and avoids accidentally disabling validation.
- Hash verification before each invocation costs a small file read but prevents executing a replaced binary under a stale receipt.
- Archive is not a dry-run; explicit confirmation and a disposable CI copy provide the safety boundary.
