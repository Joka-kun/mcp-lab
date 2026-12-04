# Recovery and rollback

A backup is not proven until it has been restored. A previous binary is not a valid rollback if the new version has irreversibly changed persistent data.

## Before a stateful change
- Record current component versions and configuration fingerprints.
- Identify persistent data and service dependencies.
- Create a consistent application-supported backup.
- Verify backup integrity and restore it in isolation.
- Record restore duration and validation results.
- Define rollback triggers and the point after which data restoration is required.

## Rollback sequence
1. Stop promotion and prevent further writes where required.
2. Restore the last known-good component version.
3. Restore compatible data if schema or state changed.
4. Start services in dependency order.
5. Verify health, authentication, MCP tool discovery and critical workflows.
6. Compare runtime versions against the lock manifest.
7. Quarantine the failed candidate and record the incident.

Diagnostics are read-only by default. Update scripts must create backups before writes, use explicit targets, verify preconditions and stop on ambiguity.
