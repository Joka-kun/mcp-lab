# MCP repository-to-review workflow

Use the same authenticated stdio endpoint for all registered workspaces with `mcp-lab server run`. Configure the worker once in the trusted launch environment.

| Variable | Example or requirement |
| --- | --- |
| `MCP_LAB_TEST_PROFILES_JSON` | Operator-approved worker/test profiles keyed by profile ID; `dev_claim` selects one via `profile_id` |
| `MCP_LAB_DEFAULT_TEST_PROFILE` | Default profile ID used when `dev_claim` omits `profile_id` |
| `MCP_LAB_REVIEWER` | Trusted reviewer executable in the pinned worker image that emits the reviewer JSON verdict |
| `MCP_LAB_BROKER_SOCKET` | Existing host broker socket |
| `MCP_LAB_DELIVERY_DESTINATIONS` | Optional JSON mapping workspace IDs to GitHub repository and base pairs, such as `{"workspace-id":["owner/repo","main"]}` |

Build the reviewer into the worker image from a trusted source. It must load its own code and dependencies independently of the candidate checkout. A reviewer's executable in the candidate checkout is outside the trusted image. The coordinator supplies a read-only JSON argv in `MCP_LAB_CHECK_FILE` from the verified run; the bundled reviewer repeats that exact check. Configure language-specific profiles with broker-allowlisted images and fixed commands, never agent-provided commands. The bundled `python-unit` profile uses `python -m mcp_lab.unittest_check`, rejecting missing, empty and entirely skipped suites. Set `--start-directory Test` in an operator profile for another test directory. Partial skips remain visible and are not full coverage. The bundled reviewer repeats execution checks; it is not an independent architectural assessment.

Use `dev_tasks` and `dev_context` to select a task. Search descriptions are bounded previews with `description_truncated`, `description_length` and the full `description_sha256`. For exact text, call `dev_context` with a task ID, workspace ID, `text_field` (`description` or `notes`), and `text_offset` / `text_limit`; continue with `next_offset` and restart if the digest changes. Text replacements now require `expected_description_sha256`; append progress via native Beads `append_notes` plus `expected_notes_sha256` from the exact task context, without rewriting requirements. A stale digest refuses the update. These text CAS operations serialize MCP Lab writers in the selected workspace; direct out-of-band writers must respect the same workspace lock. `dev_claim` returns the run ID and attempt token for the current channel. `dev_read_file` accepts the registered workspace name or UUID and reads a regular UTF-8 file up to 256 KiB from HEAD or the current worktree. `dev_submit_patch` sends a diff up to 2 MiB to the broker-backed verification flow. `dev_review` runs the trusted reviewer on the tested tree. `dev_results` returns the test outcome, and `dev_publish_preview` returns the reviewed tree, diff excerpt and digest. A new connection has a different ownership principal and may have to wait for the Beads lease before reclaiming.

After approving the preview, an operator with access to the same run state and workspace can run the existing delivery command on a networked, GitHub-authenticated channel:

```sh
mcp-lab workflow publish "$run_id" --repo "$approved_repository" \
  --base "$approved_base" --expected-tree "$approved_tree" --confirm
```

Delivery requires the configured destination and the exact approved tree under the run lock. It pushes a dedicated branch and creates a draft PR.

## Host diagnostics

Register infrastructure targets from an operator channel and grant only the needed named operations. For example, `mcp-lab infra register host-kernel --provider linux --endpoint local --operation linux.modules` grants the loaded-module inventory to a local target. Use `infrastructure_plan` and `infrastructure_execute` against the registered target to observe `linux.host`, `linux.modules` or `docker.inventory` when granted. In a container, a local Linux target observes the Core namespace. The `linux.modules` observation can see the host's loaded kernel modules when `/proc/modules` is exposed. To observe host services or containers, provision a separate restricted host-side target and credential with an operator channel that can reach it. Existing typed Docker, Compose and systemd operations stay on the operator channel. Driver installation, module changes and kernel updates require a separately designed privileged action and recovery path.
