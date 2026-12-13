## Context

The existing native Beads resolver prefers a project-local store and otherwise provisions an external one on write. Native Dolt needs writable lock/data paths even on read. OpenSpec reads may succeed while mutations are blocked by a read-only mount.

## Decisions

Inspect a fixed set of paths under the registered workspace and configured private state. No traversal, CLI invocation, file content, creation or fallback migration. Keep the existing source-of-truth and connection ceilings. Report separately the OpenSpec read accessibility and mutation readiness. For Beads consider data and gate paths independently, so scoped writable submounts are recognized. A diagnostic is advisory, never an authorization or verification receipt.

## Risks

Permissions and mounts can change after the diagnostic. Native adapters remain authoritative and fail closed. Conflicting stores require an explicit operator reconciliation.
