# Existing local Beads stores

Core keeps the project catalog read-only. Workspaces without a local Beads
store keep using the existing external store mechanism. An existing local
store must not be replaced by an empty database or duplicated.

The legacy deployment-host override maps only MCP_Lab's Beads files. Generate a plan
from a trusted, current workspace_list JSON snapshot:

    experiments/core-rs/target/debug/plan-beads-access --registry /path/to/registry.json \
      --catalog "$MCP_LAB_PROJECTS_ROOT" \
      --access-root /var/lib/mcp-lab/beads-access --owner-uid 1000 --owner-gid 1000

Use --format compose with the same arguments for the proposed Compose override.
The planner makes no writes and refuses incomplete or unsafe local stores.
Host mounts map the original owner to 65532:65532; the generated Core override
retains read-only store metadata and maps writable embedded Dolt, both Beads gates
and the three native backup artifacts (`backup/`, `backup.lock`, `dolt-backup.json`).
Native Beads backup is the only writer allowed inside the store root, so the operator
must prepare those three paths owner-only beforehand; a store where only some of them
exist is refused.

Before rollout the operator must revalidate registry and source identities,
prepare exact idmapped host mounts under a root-controlled access directory,
verify the mapped mount identities and use the generated override last.
No whole project or Docker socket is exposed to Core. Do not start Compose
with unprepared or stale sources. Preserve previous Compose selection and host
mounts for rollback. Actual idmap, two-project concurrent native operations,
restart and rollback qualification remain separate deployment gates.

This is a plan generator, not live automatic mount reconciliation.
