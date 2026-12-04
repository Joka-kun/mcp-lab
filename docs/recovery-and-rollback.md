# Recovery and rollback

MCP Lab owns the state created by its own checkout. Recovery must be scoped to that checkout and must never stop, delete or rewrite another Compose project, host service, tunnel or external system.

## Repository and change rollback

- Keep implementation on a dedicated branch and preserve the commit history.
- If a change is rejected, use a reviewed revert commit or close the unmerged PR; do not reset shared history or force-push over parallel work.
- Do not use broad `git clean`, global staging or destructive workspace cleanup.
- Preserve user changes and untracked files. Remove only files created by the current, clearly identified operation.
- Keep production deployment and repository rollback as separate decisions.

## Container and image rollback

- Every launcher operation uses the selected checkout's explicit Compose project directory and deterministic project identity.
- Inspect and manage only the image/container tags belonging to that checkout.
- Before replacing an accepted image, record its immutable image ID/digest and retain a rollback tag until the new image passes its acceptance checks.
- Rebuild from the exact Dockerfile, pinned base image, artifact hashes and dependency lock.
- Never run global `docker compose down`, volume deletion, broad container pruning or image pruning as an MCP Lab recovery step.
- Do not delete `.state/` or `.secrets/` during image rebuilds or rollback.

The launcher currently builds a project-tagged Core image. A first-class image backup/restore command is not yet implemented; preserve the previous image explicitly before replacing it.

## Project-local state and secrets

- Back up `.state/` and `.secrets/` separately, preserving ownership and restrictive permissions.
- Treat `.secrets/` as sensitive material. Store backups encrypted and never commit them.
- `.state/config.json` contains references to secrets, not the secret values themselves.
- Do not copy opaque state, credentials, tunnel profiles or project registries from the previous Home Lab installation. Configure MCP Lab from its own manifest and operator-supplied values.
- The current CLI does not yet provide a complete guided backup/restore workflow. Until it does, use an operator-controlled backup procedure and verify the restored file permissions before starting services.

## Tunnel and server recovery

Before changing a working MCP Lab tunnel/server binding:

1. Back up the current MCP Lab `.state/config.json` with restrictive permissions.
2. Record the selected server command and configured Tunnel ID.
3. Run `./bin/mcp-lab tunnel doctor` and confirm the project image/configuration are healthy.
4. Start or restart only this checkout's Compose tunnel service.
5. Verify the container health and perform MCP initialize/tools/list discovery.
6. If acceptance fails, stop only this checkout's tunnel service and restore the saved MCP Lab configuration.
7. Re-run the doctor and read-only protocol verification before trying again.

The launcher checks Compose Tunnel ID labels and visible host processes before tunnel start/restart. If another container or an unowned/unknown host process may own the same Tunnel ID, startup fails closed. It does not kill or stop another project or legacy service. Never run two tunnel-client processes for the same Tunnel ID.

A previous system's tunnel configuration is not imported automatically. The operator must explicitly configure the MCP Lab installation with the intended Tunnel ID and Runtime API Key.

## Developer data and future recovery gates

The Developer profile is not yet installed or end-to-end qualified. Its eventual recovery contract must use each upstream product's native mechanisms:

- Beads: preserve and restore its embedded Dolt-backed task state using supported Beads procedures.
- OpenSpec: back up the project-local specifications, active changes and archives as ordinary version-controlled project files.
- Codebase Memory: treat the index as rebuildable; after restore, re-index a clean committed Git revision and verify coverage and HEAD freshness.
- Superpowers: restore plugin availability through the supported agent-native installation mechanism; it is not a background service or project database.

Independent component update, backup, restore and rollback tests remain release gates. Do not mark recovery complete based only on the presence of files or binaries.
