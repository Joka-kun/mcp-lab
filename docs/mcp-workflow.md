# MCP repository-to-review workflow

Begin with [workspace orientation](agent-navigation.md) and check the returned profile, Git state and native dependencies. [Check task scope](agent-navigation.md#match-the-scope-before-starting-work) before starting or duplicating work.

Keep the ownership `attempt_id` from `dev_claim` for every subsequent mutation. The `attempt.id` in the verification result identifies evidence only.

Start ready work with `dev_claim`, not a manual `in_progress` status. Follow
`handoff.tool`: `awaiting_candidate` means the agent must prepare and submit
the diff with `dev_submit_patch`. No Worker is running at this stage.
`dev_resume` does not submit a draft. Inspect stale bases, exhausted attempts
and cancelled runs rather than retrying them. A completed check is not review,
publication or task closure.

Find the issue in `dev_task_search`, then pass its ID and workspace ID to
`dev_context`. The same Bead shows `run.status` and `handoff.stage` while
its native `task.status` still controls Beads readiness and ownership.
A verified run moves to review, a revised patch or a publication preview
as appropriate. A recorded PR leads to checking that PR and its CI on GitHub,
not opening another PR or assuming a merge or deployment. `dev_queue`
remains an execution diagnostic, not another task list.

On MCP interface 16 or later, use `dev_queue(workspace_id=..., view="capacity")`
without paging to estimate how many **additional** Workers fit. The overview's
`worker_capacity` counts standard Workers, not arbitrary profiles. This view
compares `standard_worker_slots` with `profile_slots` for the approved IDs,
including the workspace default. Each count assumes only that profile runs;
do not add them together.

The estimate uses the host CPU quota, free memory and disk plus the Broker's
remaining CPU, memory, PID and Worker budgets at `sampled_at`. A zero means
a known constraint prevents a fit; `null` means a missing or stale observation
(`unknown_sources`). Refresh before planning. The view reserves nothing and
cannot see all staging reservations, coordinator settings or per-container
limits. Actual admission may be lower. Interfaces 14 and 15 have only the
standard estimate.

Use the same authenticated stdio endpoint for all registered workspaces with `mcp-lab server run`. Configure the worker once in the trusted launch environment.

| Variable | Example or requirement |
| --- | --- |
| `MCP_LAB_TEST_PROFILES_JSON` | Operator-approved worker/test profiles keyed by profile ID; `dev_claim` selects one via `profile_id` |
| `MCP_LAB_DEFAULT_TEST_PROFILE` | Default profile ID used when `dev_claim` omits `profile_id` |
| `MCP_LAB_REVIEWER` | Trusted reviewer executable in the pinned worker image that emits the reviewer JSON verdict |
| `MCP_LAB_BROKER_SOCKET` | Existing host broker socket |
| `MCP_LAB_DELIVERY_DESTINATIONS` | Optional JSON mapping workspace IDs to GitHub repository and base pairs, such as `{"workspace-id":["owner/repo","main"]}` |

Build the reviewer into the worker image from a trusted source. It must load its own code and dependencies independently of the candidate checkout. A reviewer's executable in the candidate checkout is outside the trusted image. The coordinator supplies a read-only JSON argv in `MCP_LAB_CHECK_FILE` from the verified run; the bundled reviewer repeats that exact check. Configure language-specific profiles with broker-allowlisted images and fixed commands, never agent-provided commands. The bundled `python-unit` profile uses `python -m mcp_lab.unittest_check`, rejecting missing, empty and entirely skipped suites. Set `--start-directory Test` in an operator profile for another test directory. Partial skips remain visible and are not full coverage. The bundled reviewer repeats execution checks; it is not an independent architectural assessment.

Use `dev_tasks` and `dev_context` to select a task. Search descriptions are bounded previews with `description_truncated`, `description_length` and the full `description_sha256`. For exact text, call `dev_context` with a task ID, workspace ID, `text_field` (`description` or `notes`), and `text_offset` / `text_limit`; continue with `next_offset` and restart if the digest changes. Text replacements now require `expected_description_sha256`; append progress via native Beads `append_notes` plus `expected_notes_sha256` from the exact task context, without rewriting requirements. A stale digest refuses the update. These text CAS operations serialize MCP Lab writers in the selected workspace; direct out-of-band writers must respect the same workspace lock. `dev_claim` returns the run ID and attempt token for the current channel. `dev_read_file` accepts the registered workspace name or UUID and reads a regular UTF-8 file up to 256 KiB. Set `revision` to `head` (the default) or `worktree`; commit SHAs are not accepted. `dev_submit_patch` sends a diff up to 2 MiB to the broker-backed verification flow. Submit a changed diff directly with `dev_submit_patch`. Use `dev_resume` to retry the saved candidate or recover interrupted work; it can queue verification immediately. While verification is active, inspect `dev_results` before submitting another patch. `dev_review` runs the trusted reviewer on the tested tree. `dev_results` returns the test outcome, and `dev_publish_preview` returns the reviewed tree, diff excerpt and digest. A new connection has a different ownership principal and may have to wait for the Beads lease before reclaiming. `dev_queue` without arguments retains the global queue-depth/recent-runs view. Pass `workspace_id` for the verified candidate inventory or add `view="unfinished"` for [cross-chat recovery](agent-navigation.md#resume-work-across-chats); optionally set `limit` (1–100) and continue with `next_cursor`. Candidate pages are bound to that workspace, its current Git HEAD, and a workspace-scoped workflow-event snapshot; if the workspace changes while paging, restart without the old cursor. The inventory includes candidate base/tree, allowlisted review decision, duplicate/conflict and publication summaries, and whether the base is stale. It does not expose run attempts, ownership tokens, patches, or secrets; merged/deployed state is unknown.

Agents sharing one MCP channel should each call `dev_session_open` and retain their private `session_token` for ownership-related developer calls. This capability selects a separate logical principal; `agent_id` remains advisory. Never share tokens in notes or logs. Legacy calls retain channel ownership. Possession of the token, not actual chat identity, is authenticated; process restart invalidates capabilities, and recovery uses the native lease. No extra service or state store is required.

After approving the preview, an operator with access to the same run state and workspace can run the existing delivery command on a networked, GitHub-authenticated channel:

```sh
mcp-lab workflow publish "$run_id" --repo "$approved_repository" \
  --base "$approved_base" --expected-tree "$approved_tree" --confirm
```

Delivery requires the configured destination and the exact approved tree under the run lock. It pushes a dedicated branch and creates a draft PR.

## Host diagnostics

Register infrastructure targets from an operator channel and grant only the needed named operations. For example, `mcp-lab infra register host-kernel --provider linux --endpoint local --operation linux.modules` grants the loaded-module inventory to a local target. Use `infrastructure_plan` and `infrastructure_execute` against the registered target to observe `linux.host`, `linux.modules` or `docker.inventory` when granted. In a container, a local Linux target observes the Core namespace. The `linux.modules` observation can see the host's loaded kernel modules when `/proc/modules` is exposed. To observe host services or containers, provision a separate restricted host-side target and credential with an operator channel that can reach it. Existing typed Docker, Compose and systemd operations stay on the operator channel. Driver installation, module changes and kernel updates require a separately designed privileged action and recovery path.

## Coordinating work from multiple chats

1. Open a separate logical session per chat. Keep its token private. Use the same token on the claim, submission, review and delivery calls. Clients without a token cannot rotate another live legacy claim by repeating it.
2. Call `dev_queue(workspace_id=...)` and continue with `cursor=next_cursor`. Use the representative `run_id` for each base/tree pair. Check `stale_base`, `conflict`, `review_decision` and publication before selecting work. The queue is a discovery view. A recorded PR alone proves neither merge nor deployment.
3. For a single approved patch, request `dev_publish_preview(run_id=..., page_offset=0)`. For 2–8 compatible approved runs, give the first ID as `run_id` and the others in `combine_with`. Keep that ordered selection fixed. Decode each page's base64 `data`, use the returned `next_offset` as `page_offset`, and pass the initial `payload_sha256` as `expected_payload_sha256`. Stop at a null offset. Check the digest of the joined bytes before decoding UTF-8.
4. Integration replays the selected changes in disposable Git checkouts and rejects a different workspace, stale base or unresolved conflict. The proposal has `verified=false`. Reuse or create the integration task for the selected candidates and send the combined diff through `dev_submit_patch`. Require the same base and proposed tree in the result and obtain independent review. Resolve conflicts in a new candidate and repeat verification. Never reuse source approvals for another tree.
5. Present the final preview and obtain publication confirmation. Use the bound publication path once. Retain the publication receipt and full run, base, published head and tree IDs.

### Recover a stale candidate on the same Bead

For a verified run, `dev_publish_preview(run_id=...)` without paging compares the
reconstructed candidate with the registered checkout's **committed** HEAD. Its
`head_preflight` is advisory; it neither checks remote main nor reports delivery.
Read `status` alongside the observed `head_sha`:

- `current`: no base change. Follow the normal review and publication workflow.
- `unchanged_paths`: HEAD descends from the recorded base and the candidate's
  paths are untouched. A replay still requires fresh verification and review.
- `content_present`: the exact file changes, including modes, are already in
  HEAD. Check the original task and PR evidence instead of replaying them.
- `overlapping_changes` or `unknown`: inspect manually. Partial matches, path
  collisions, missing history or insufficient evidence never authorize replay.

With MCP interface 15 or later, claim the original Bead with a full
connection to requeue an eligible stale failed or verified run. Check that the selected **clean named branch** is the intended
target. For a GitHub project, verify the remote branch, SHA and publication
history independently. Core only sees recorded receipts.
Inspect the saved patch and verify its SHA-256 from the checkpoint draft or
verified preview. A failed run must have its input bound to the saved draft.
With a current lease, call `dev_rebase` with `run_id`,
`attempt_id`, `expected_base`, `expected_head`, `expected_branch`,
`expected_revision` (zero if there is no checkpoint), `expected_candidate_sha256`
and the same private `session_token` used for the claim.

This rechecks the exact candidate in isolation. It does not edit the workspace
or its Git index, transfer an approval, publish, or reopen cancelled work.
Completed runs, publication in progress and exhausted attempts are not eligible.
Success means **queued**, not verified. Retain the returned `base_commit`,
`proposed_tree` and `checkpoint_revision`. Check `dev_results` before retrying
and obtain a new review on the resulting tree.

### MCP Lab repository release

For this repository only, use the operator checkout with an authenticated GitHub CLI after the Draft PR receipt exists. Run the following without flags for a read-only plan.

```sh
python3 scripts/release-reviewed.py --run-id "$run" --base "$base" --head "$published" --tree "$verified_tree"
```

With approval, append `--confirm-merge` to mark a green draft ready and request a merge. Retry the read-only plan until both CI and Secret scan on the exact merge commit succeed. A changed main or different tree requires reconciliation. Append `--confirm-sync` on each authorized checkout to fast-forward a clean main. Verify the merged branch is removed after delivery. This helper requires GitHub merge commits with the approved base and PR head as parents.

Only after separate production confirmation, run the returned `deployment_argv` on the intended deployment checkout with its persistent Compose configuration. The paired updater checks Broker idleness, keeps the baseline image and snapshots, checks both image IDs, the requested SHA, Core readiness and the tool catalog, and attempts rollback on failure. Retain update-history.jsonl, the image ID, backup locations, main CI run IDs, and a fresh live status. If the script reports an unverified stop or failed restore, follow [recovery](recovery.md) before resuming. Never infer health from the PR state.

Compose now starts the existing queue coordinator as the Core command. Stdio clients continue through `docker compose exec -T mcp mcp-lab server run`. The coordinator drains submitted work and respects Beads readiness. It does not claim arbitrary tasks. Parallelism depends on actual budgets and the job profile. Lightweight worker counts are not a capacity promise for full test suites.

## Automatic project integration in the Rust preview

Compose starts the `integration` service with the same image as Core. It reads
the operator's schema-12 registry and registered Git projects every 30 seconds.
It has no network or Docker socket. No chat needs to copy run IDs or patches.
The source registry must already contain approved Worker receipts. A new
preview installation waits for that registry and does not fabricate runs.

One workspace corresponds to one integration group. The service selects
two to eight unpublished, approved, verified runs at the current HEAD with
distinct Beads tasks and a common project identity. Older bases and completed
tasks are excluded. The service requires a standalone Git clone with its own
object store. It checks each result against its reviewed tree, combines
identical trees once, and replays the final patch in a clean private index.
Selection and output ordering use run ID. Conflicts, ambiguous task ownership,
more than eight candidates or stale evidence block the batch.

The service atomically replaces one JSON file per workspace in the private
Compose volume `proposals`. It removes invalidated proposals on refresh.
A stopped watcher can leave a stale file. Recheck the base and sources before
using a proposal. Treat the embedded patch as private, untrusted source data.

```sh
docker compose logs --tail 20 integration
docker compose exec -T integration cat "/var/lib/mcp-integrations/$WORKSPACE_ID.json" |
  jq 'del(.patch)'
```

For an immediate read-only recomputation, use
`docker compose exec -T integration mcp-lab workflow integrate "$WORKSPACE_ID"`.
The JSON contains the base commit, source runs, Beads tasks, proposed tree,
UTF-8 patch and its SHA-256. A successful replay proves tree identity only.
The proposal has `verified=false`. Submit the combined patch as new work,
run the approved profile and review the combined tree before publication.
The service never closes Beads, mutates Git refs or deploys a stack.
