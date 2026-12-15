# Self-hosting: MCP Lab develops MCP Lab

MCP Lab is a first-class project inside MCP Lab. An agent registers the
checkout as an ordinary workspace, analyses it through Codebase Memory, tracks
work in Beads, drives changes through OpenSpec, runs the Broker/Workers, and
publishes, deploys and recovers — all through the same MCP tool catalog used
for any other project. No special workflow is required.

This document records why earlier iterations bypassed the MCP tools and what
was changed so the agent no longer has to.

## Root causes and fixes

**1. The own MCP interface was unavailable to the agent.**
The agent connects with `mcp-lab server run` over stdio. When the harness did
not configure that endpoint, the tools were simply absent and the agent fell
back to Git/SSH/CLI. The interface is part of the core (`mcp_lab.server`); the
fix is operational: point the harness at `mcp-lab --root <checkout> server run`
and the full catalog is exposed. Nothing in the core depends on GitHub.

**2. Different registries existed for one project.**
The state root is environment-selected (`MCP_LAB_STATE_DIR`, else
`MCP_LAB_ROOT`/cwd `.state/registry`, else the XDG legacy path). The production
container and the host CLI therefore resolved different state roots and the same
checkout was registered twice under different workspace IDs and paths. This is
by design — each deployment owns its state — but self-hosting must pick one
registry. Convention: the self-hosting agent exports a single
`MCP_LAB_STATE_DIR` (or relies on the checkout `.state`) and never mixes the
production container state with the host CLI state.

**3. The agent addressed the wrong Beads store.**
Beads resolves per workspace: `<workspace>/.beads` when present, otherwise the
external store `beads/<workspace-id>` under the state root, and refuses a
workspace that has both. A wrong registry (cause 2) yields a wrong workspace ID
and therefore a wrong store. Fixing the registry convention fixes this; the
store resolution itself is deterministic and guarded.

**4. OpenSpec was not found at the registered path.**
OpenSpec operations resolve `<workspace root>/openspec` through
`resolve_workspace`, which rejects a replaced or non-canonical path. Again a
wrong registry (cause 2) points at the wrong root. The strict canonical-path
check is intentional; the fix is the registry convention, not a weaker check.

**5. Beads tasks could not be completed without a workflow run.**
Fixed by `dev_task_complete` / `beads.close_task`: ordinary tasks close with a
compare-and-swap status transition and evidence notes, without `run_id` /
`attempt_id`, while run-bound tasks keep their execution-evidence requirements.
Ownership and CAS guards are unchanged.

**6. Publication and deployment ran outside the main workflow.**
Publication is a first-class MCP operation (`dev_publish_preview`,
`dev_publish_export`, `dev_publish_local`, `dev_record_publication`). The
qualified Compose update (`scripts/compose-update.sh`) and state backup are
host operations; they are reachable over MCP through `host_terminal` and the
infrastructure Compose operations, and backup is now also a dedicated tool
(cause 7). The agent no longer needs raw SSH for them.

**7. Required operations missing from the catalog.**
State backup/restore is now exposed as `lab_backup` (create/list/verify/
restore), closing the recovery gap. Qualified deployment remains a confirmed
host operation (`compose-update.sh`, or the infrastructure Compose operations)
because it must not create a circular dependency on a running Core.

## Self-hosting workflow

Register the checkout once, then drive everything through MCP:

- `project_attach` / `project_discover` — register MCP Lab as a workspace.
- `codebase_index` / `codebase_search` / `codebase_trace` — analyse own source.
- `dev_task_create` / `dev_task_update` / `dev_task_complete` — Beads lifecycle.
- `openspec_create_change` / `openspec_write_artifact` / `openspec_validate` /
  `openspec_archive` — change lifecycle.
- `dev_submit_patch` → `dev_review` → `dev_publish_*` — Broker/Workers verify
  and publish in a disposable checkout.
- `lab_backup` — snapshot and restore state.
- `host_terminal` / infrastructure Compose operations — qualified deploy and
  recovery on the deployment host.

## Bootstrap and recovery

Recovery must not require a running MCP Lab. `scripts/compose-update.sh` is a
standalone host script (snapshot, update, rollback, SHA check) and `mcp-lab
backup` / `lab_backup` operate on the state root directly. The version under
development never mutates the running control plane except through a confirmed
deployment, and the minimal bootstrap (`./mcp-lab`, which materialises the
pinned runtime) is independent of any already-running instance.