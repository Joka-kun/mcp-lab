# Design

## Context

See `proposal.md` for the motivation. The current component inventory already receives an explicit project root, but component payload discovery and installation use the process-wide SQLite registry path. The registry database remains independently selected by `MCP_LAB_STATE_DIR`/`default_state_dir()` and stores active-version metadata.

## Goals / Non-Goals

**Goals:**
- Make the selected project root the authority for component payload files.
- Keep registry database placement and behavior unchanged.
- Preserve verified components already installed in bundles or the legacy registry-side path.
- Keep inventory on the read-only, low-import path.

**Non-Goals:**
- Move, delete, rehash or rewrite existing component installations as a migration.
- Change component manifest pins, activation policy, MCP tool signatures or registry schema.
- Change host control-plane ownership or container deployment topology.

## Decisions

1. **Canonical payload directory is `<project>/.state/components/`.** Component install, evidence, status and inventory derive this path from their `project_root` argument. This matches the existing repository-local contract and isolates temporary or managed project roots. SQLite registry state continues to use `default_state_dir()`.
2. **Read order is bundled, canonical project-local, then legacy registry-side.** A verified canonical installation wins when duplicate paths exist. If only a valid legacy installation exists, callers reuse it and do not download another copy. Existing files are not moved or modified. A new download is installed under the canonical directory.
3. **Keep the common-root check request-local.** Inventory resolves `.state/components` once per call, then checks each component/version path with no-follow metadata inspection. No path identity is cached between calls.
4. **Defer registry imports to active-version lookup.** `artifacts` must not import `mcp_lab.state` at module import time. The active-version helper imports state only when it needs SQLite activation metadata; artifact payload lookup itself does not depend on registry availability.
5. **Status degrades through its existing contract.** With registry state unavailable, component inventory can still use the project path and status reports registry counts as unavailable/unknown. No status request performs writes or installer work.

## Risks / Trade-offs

- **Legacy and canonical copies may coexist** → prefer canonical for the same selected version, but keep both untouched and report only the resolved executable.
- **A project root can be unavailable or unsafe** → retain existing canonical-path validation and reject symlinked state segments; do not fall back to a different project's payloads.
- **The registry may contain an active version with a bad catalog digest** → preserve the current fail-closed identity check; do not silently select another version.

## Migration Plan

No bulk migration. Deploy code that reads both paths and writes only the canonical path for new installs. Keep the prior image and state backup for rollback. Rollback restores the prior code path; existing files are unchanged, so no reverse file migration is needed.

## Open Questions

None.
