# ADR 0011: Expose Codebase Memory through the scout profile

- Status: Accepted
- Date: 2026-12-05

## Context

Codebase Memory 0.12.1 is a mature native indexer and MCP server. Its default tool profile includes maintenance operations such as index_repository, project deletion and ADR management. Its analysis profile also includes trace ingestion. Exposing either profile directly to an agent would grant more authority than required for repository understanding.

MCP Lab needs the upstream graph, search, trace and source-inspection capabilities while keeping index mutation and project lifecycle under controlled operations.

## Decision

1. The agent-facing Codebase Memory MCP server MUST start with --tool-profile=scout.
2. The all and analysis profiles MUST NOT be exposed through the agent-facing MCP channel.
3. The scout tool set is the read-only query surface: graph search, path trace, code snippets, file outline, architecture, project listing, index status and coverage.
4. Index creation and maintenance MUST use explicit, bounded one-shot CLI operations outside the agent-facing tool surface.
5. Every maintenance operation MUST set CBM_ALLOWED_ROOT to the selected workspace and use fixed executable/argv, explicit cwd, bounded runtime and output.
6. Cache and runtime state MUST live outside Git. Disable watcher, auto_watch and auto_index by default; indexing is explicit.
7. Graph results MUST be associated with the exact indexed Git SHA and coverage state before being used as evidence.

## Consequences

- The agent can inspect code structure without receiving project deletion, index mutation, ADR management or trace-ingestion tools.
- Indexing is a separate lifecycle operation and can be scheduled, bounded and audited independently.
- Codebase Memory remains the owner of its graph and cache; MCP Lab does not duplicate its index.
- CI verifies the amd64 scout tool allowlist and calls status, coverage and search over native MCP STDIO. ARM64, signed checksum verification, exact-revision freshness, rebuild/recovery and production lifecycle integration remain open qualification gates.
