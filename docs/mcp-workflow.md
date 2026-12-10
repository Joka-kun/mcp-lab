# MCP repository-to-review workflow

Use the same authenticated stdio endpoint for all registered workspaces with `mcp-lab server run`. Configure the worker once in the trusted launch environment.

| Variable | Example or requirement |
| --- | --- |
| `MCP_LAB_WORKER_IMAGE` | Immutable Docker image ID or repository digest, present in the broker's image allowlist |
| `MCP_LAB_WORKER_CHECK` | JSON array with the approved executable and its fixed arguments |
| `MCP_LAB_WORKER_REVIEWER` | Trusted executable in the pinned image under `/opt/mcp-lab-review` that emits the existing reviewer JSON verdict |
| `MCP_LAB_BROKER_SOCKET` | Existing host broker socket |
| `MCP_LAB_DELIVERY_DESTINATIONS` | Optional JSON mapping workspace IDs to GitHub repository and base pairs, such as `{"workspace-id":["owner/repo","main"]}` |

Build the reviewer into the worker image from a trusted source. It must load its own code and dependencies independently of the candidate checkout. A reviewer's executable in the candidate checkout is outside the trusted image.

Use `dev_tasks` and `dev_context` to select a task. `dev_claim` returns the run ID and attempt token for the current channel. `dev_read_file` accepts the registered workspace name or UUID and reads a regular committed UTF-8 file up to 60 KiB, from the run's base revision when a run ID is supplied. `dev_submit_patch` sends a diff up to 2 MiB to the broker-backed verification flow. `dev_review` runs the trusted reviewer on the tested tree. `dev_results` returns the test outcome, and `dev_publish_preview` returns the reviewed tree, diff excerpt and digest. A new connection has a different ownership principal and may have to wait for the Beads lease before reclaiming.

After approving the preview, an operator with access to the same run state and workspace can run the existing delivery command on a networked, GitHub-authenticated channel:

```sh
mcp-lab workflow publish "$run_id" --repo "$approved_repository" \
  --base "$approved_base" --expected-tree "$approved_tree" --confirm
```

Delivery requires the configured destination and the exact approved tree under the run lock. It pushes a dedicated branch and creates a draft PR.

## Host diagnostics

Register infrastructure targets from an operator channel and grant only the needed named operations. For example, `mcp-lab infra register host-kernel --provider linux --endpoint local --operation linux.modules` grants the loaded-module inventory to a local target. Use `infrastructure_plan` and `infrastructure_execute` against the registered target to observe `linux.host`, `linux.modules` or `docker.inventory` when granted. In a container, a local Linux target observes the Core namespace. The `linux.modules` observation can see the host's loaded kernel modules when `/proc/modules` is exposed. To observe host services or containers, provision a separate restricted host-side target and credential with an operator channel that can reach it. Existing typed Docker, Compose and systemd operations stay on the operator channel. Driver installation, module changes and kernel updates require a separately designed privileged action and recovery path.
