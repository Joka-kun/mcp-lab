# Update MCP Lab from a private operator session

Interface 14 and later use a systemd user socket on the deployment host. Only the dedicated owner account may access it. The deployment account needs Git, curl, Docker Compose, Python 3.12 and the existing paired installation. Never grant this account or the socket to contributors. Filesystem access is the authority. A GitHub login is not authenticated by this socket. A client with unrestricted host access to that account already has equivalent power.

## One-time enablement

Install a reviewed checkout with interface 14 or later including the updated scripts/compose-update.sh on the host. Keep it separate from the editable development repository. Install the same approved wheel and its locked dependencies in the private environment at ~/.local/share/mcp-lab/operator. Use a persistent user manager with lingering enabled. Use a dedicated registry outside the checkout for the host operator. Register the installation and local Git roots once using the installed CLI with that registry selected.

~~~sh
export MCP_LAB_STATE_DIR="$HOME/.local/state/mcp-lab-owner/registry"
operator="$HOME/.local/share/mcp-lab/operator/bin/mcp-lab"
"$operator" workspace add deployment "$INSTALL_ROOT"
"$operator" workspace add local-source "$LOCAL_ROOT"
~~~

Set the following in ~/.config/mcp-lab/update.env with mode 0600. Replace the example values with literal operator settings. Use the existing project's complete ordered Compose file list. The local ID and GitHub repository are independent. Omit an unused source. Keep the installation's .env in place.

~~~text
MCP_LAB_STATE_DIR=/absolute/private/registry
MCP_LAB_UPDATE_INSTALL_ID=registered-installation-uuid
MCP_LAB_UPDATE_LOCAL_ID=registered-local-source-uuid
MCP_LAB_UPDATE_REPOSITORY=owner/repository
COMPOSE_PROJECT_NAME=installed-project
COMPOSE_FILE=/absolute/compose.yaml:/absolute/selected-override.yaml
MCP_LAB_IMAGE=mcp-lab:local
~~~

Install deploy/mcp-lab-update.socket and deploy/mcp-lab-update@.service in ~/.config/systemd/user, reload the user manager and enable the socket with systemctl --user enable --now mcp-lab-update.socket. Set MCP_LAB_UPDATE_SOCKET to the absolute path $XDG_RUNTIME_DIR/mcp-lab-owner/update.sock exclusively in the owner's private full MCP launcher. A dedicated host-side stdio launcher can use this path directly. Do not mount it into shared Core or worker containers. The host and the socket must survive the Core restart.

## Agent procedure

1. Call lab_update_status to compare the live build, local HEAD and public GitHub main. A null SHA means unavailable. Local changes must be committed and the working tree clean. Verify local CI against the exact trusted revision. For GitHub confirm the merged PR checks. The host additionally checks GitHub Actions CI and Gitleaks for main before building. Local updates work without GitHub.
2. Call lab_update_preview with source local or github. Show the operator the returned baseline, target commit, source and plan ID. Explain that this replaces Core and Broker, rehearses the image, takes a snapshot and interrupts connections. Obtain separate explicit consent. Never select untrusted code.
3. Call lab_update_apply with that source, plan_id and confirmed=true. The service builds a private clone without switching branches. Only the image changes. The deployment checkout, selected Compose files, host helper and persistent configuration stay pinned. Changes requiring new host scripts or configuration require separate maintenance.
4. After reconnecting inspect lab_update_history and lab_update_status. A started response only confirms durable dispatch. Check lab_status, catalog, Broker health and the operator update-history.jsonl backup receipt. Never blindly resubmit. An unresolved job blocks new previews. Inspect the journal and reconcile against the running pair and backup before moving an unresolved receipt into a separate private archive while the socket is stopped.
5. For manual software rollback preview source rollback and confirm the exact old image with lab_update_rollback(plan_id, confirmed=true). The previous successful transaction must match the installed pair. Keep the rollback image. This retains current data. Failed upgrades use the existing automatic snapshot and image recovery. A destructive restore requires separate confirmation.

The first update cannot bootstrap an older running catalog. Installing the owner helper and exposing the socket are explicit operator actions.

## Stage a Rust registry from schema 10

For an offline rehearsal, mount a private snapshot of the state parent read-only.
Set `MCP_LAB_STATE_DIR` to its registry directory. The parent must include the
existing registry maintenance lock. Mount a separate empty directory owned by
the container user with mode 0700 at `/state`. Run the candidate image with
arguments `registry stage-v10` and networking disabled.

The command accepts a schema-10 registry up to 512 MiB. It checks the schema,
copies the SQLite snapshot, adds the verified-event index and checks integrity
and foreign keys before publishing `/state/registry/state.sqlite3` at schema 12.
Keep the original mount untouched. To abandon a rehearsal, leave the original
deployment selected. Never point the old writer at the staged copy.

This command stages SQLite only. Beads, component stores, credentials, worker
queues and service configuration require separate qualification before cutover.
