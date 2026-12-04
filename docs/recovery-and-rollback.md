# Recovery and rollback

A runtime migration is not a production cutover. The current migrator is read-only and has no writable project mount; it cannot change the source or runtime destination. The future copy-only stager must preserve the original source until the new containerized runtime is accepted.

## Repository migration rollback

- The migration job must never modify the original source tree.
- The source tree is mounted read-only; only files created by the current migration attempt may be rolled back.
- It never copies project indexes, databases, secrets, tunnel profiles or service state.
- The imported runtime is committed on a feature branch; if rejected, close the PR and leave the original source/service untouched.
- The generated runtime/SOURCE-MANIFEST.json records every imported file hash.

## Container rollback

- Compose operations must always use the selected checkout's explicit project directory and project identity.
- Stop or remove only the MCP Lab Compose project; never use global docker compose down, broad container pruning or volume deletion.
- Do not delete .state/ or .secrets/ during image rebuilds or rollback.
- Keep the last accepted image tag/digest and the previous server command available until the new runtime is accepted.

## Tunnel/server rollback

Before switching the active tunnel:

1. Record the current server command and Tunnel ID.
2. Verify that no other active container owns the same Tunnel ID.
3. Stop only the old tunnel process that the owner explicitly selected for cutover.
4. Start the MCP Lab Compose tunnel service.
5. Verify tunnel-client doctor, container health, MCP discovery and a read-only tool call.
6. If acceptance fails, stop only the MCP Lab tunnel service and restore the previous server binding/process.

Never run two tunnel-client processes for the same Tunnel ID. The host-side Compose launcher must check container metadata before start and must not kill or stop containers owned by another project.

## Stateful changes

Project indexes and registries are intentionally rebuilt after migration. If any later tool migration changes persistent state, use an application-supported backup and restore rehearsal before promotion. Application state remains in the project-local .state/ directory.


## Current migration safety

The only enabled migration operation is `--check`, executed in the read-only migrator container. It uses tmpfs `/tmp` and does not write project files. There is currently nothing to roll back. The future stager must record exactly which runtime files it creates and roll back only those files if acceptance fails. Git publication and production cutover are separate operations.
