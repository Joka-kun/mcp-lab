# Design: Core-level Codebase Memory graph proxy

## Request flow

1. The agent calls one of the four MCP Core graph tools with a registered `workspace_id`.
2. MCP Lab resolves the registry entry and verifies the owner-only receipt, canonical root, Git root/HEAD, clean working tree, component version, artifact digest and installed binary digest.
3. MCP Lab invokes a fixed, allowlisted Codebase Memory CLI tool under `--tool-profile=scout`; user input is JSON data, never argv fragments.
4. Search, trace and snippet results are parsed as JSON. File paths are extracted from named fields or table columns. A non-empty result with no verifiable source path is rejected.
5. Every result path must already be recorded as `metadata_match` in the receipt. MCP Lab sends all paths in one bounded `check_index_coverage` call and requires matching generation, complete hash records, `status=no_recorded_issue` and `freshness=metadata_match` for each path.
6. Only then does MCP Lab return the result with workspace ID, project ID, Git SHA and verified paths.
7. File outline is path-scoped: the exact relative path is checked before invoking `get_file_outline`.

## Boundaries

- Codebase Memory remains the only graph/index owner.
- MCP Lab owns workspace registration and freshness policy.
- Only the read-only scout profile is reachable from agent tools. Indexing stays in explicit local CLI operations.
- All native calls inherit bounded timeout/output handling and an explicit environment.
- Coverage requests are capped at 128 paths and sent in one call to avoid per-result subprocess overhead.

## Failure behavior

Missing or stale receipts, dirty worktrees, Git SHA changes, binary/version changes, unregistered workspaces, malformed upstream JSON, unrecorded paths, partial coverage and unknown result paths are errors. No partial graph response is returned when any result path cannot be verified.
