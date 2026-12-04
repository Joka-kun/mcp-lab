# Recovery and rollback

A migration is not a production cutover. The copy-only import must preserve the original source until the new runtime is accepted.

## Repository migration rollback

- The migration script never modifies the original source tree.
- It never copies or deletes project indexes, databases, secrets, tunnel profiles or service state.
- The imported runtime is committed on a feature branch; if rejected, close the PR and leave the original source/service untouched.
- The generated runtime/SOURCE-MANIFEST.json records every imported file hash.

## Tunnel/server rollback

Before switching the active tunnel:

1. Record the current server command and profile identity.
2. Stop the single active tunnel-client process for the Tunnel ID.
3. Change only the local server command to the last known-good argv.
4. Run mcp-lab tunnel doctor.
5. Start one tunnel-client process.
6. Verify readiness, MCP discovery and a read-only tool call.

Never run old and new tunnel-client processes concurrently with the same Tunnel ID. The CLI refuses to enable or restart the service while another tunnel-client process has the same Tunnel ID or an unidentifiable profile-based identity. It never kills an existing process.

## Stateful changes

Project indexes and registries are intentionally rebuilt after migration. If any later tool migration changes persistent state, use an application-supported backup and restore rehearsal before promotion.
