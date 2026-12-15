# MCP Lab engineering contract

## Repository and deployment

- Work directly in the registered source checkout. Resolve its root, configured remote and default branch from the workspace binding and Git. Keep machine-specific paths and accounts in operator settings.
- **Runtime entry point:** the root `./mcp-lab` wrapper (pinned uv runtime, `uv sync --locked --no-dev`, then `.venv/bin/mcp-lab`). CLI entry point is `mcp_lab.cli:main`.
- **Tests:** `python -m unittest discover -s tests` from the checkout root. There is no pytest config, no conftest and no markers; tests are `unittest` and must stay hermetic via `HermeticStateMixin` / `MCP_LAB_STATE_DIR`.
- Use compose.yaml and only the overrides selected by the operator on the registered target. Resolve the host, Compose project and state root from deployment configuration.
- Require separate confirmation before a production rollout. Never restart, rebuild or reconfigure a live stack as a side effect of development.
- **State:** operator state lives under the state root (`MCP_LAB_STATE_DIR`), not in the checkout. Never write runtime state into the source tree.
## Source-of-truth ownership

- **ROADMAP.md** records engineering milestones and outstanding work. OpenSpec carries detailed requirements and implementation tasks. Beads owns engineering tasks and dependencies, with one native store per registered workspace: reuse `<workspace>/.beads` when present; otherwise the first task mutation provisions `beads/<workspace-id>` under MCP Lab's private state directory via pinned Beads `BEADS_DIR` and `--stealth`. Read-only task listing never creates a store. Never make a source checkout writable or create `.beads` inside it just to enable task tracking. The repository ships its MCP Lab configuration and initial backlog. SQLite owns execution history.
- **OpenSpec** owns significant requirements, proposals, design decisions and change lifecycle.
- **Codebase Memory** owns its derived code index. Its results are trusted only after a successful index for the exact Git revision and coverage verification.
- **Superpowers** supplies the selected agent's engineering skills and methodology.
- **Git** is authoritative source history; GitHub owns PR collaboration and CI.
- **MCP Lab** owns the self-hosted control plane: installation, workspace selection, profiles, access control, integration lifecycle, diagnostics, audit, backup and recovery.
- **Standalone product boundary:** MCP Lab must not depend on a preinstalled Home Lab or any external host-management control plane for project registration, task tracking, source access, deployment or recovery. Never query or register with an installed Home Lab AI-dev service, project registry, API or connector. Existing installations are not a source of truth.

## Before implementation

1. Check the roadmap and matching OpenSpec change for scope, dependencies and acceptance criteria. Reuse an existing implementation branch or PR when present.
2. Record the base commit and verification scope in the relevant change or PR. Use disposable workspaces to qualify native components.
3. For significant changes, create/update an OpenSpec change and run native validation before implementation. If OpenSpec is not yet installed, bootstrap its pinned standalone binary and validate; keep the change open until implementation and verification are complete.
4. Do not run `openspec init` or `openspec update` as a background setup step: those commands can generate or remove agent skills/commands and touch files outside the repository. Make agent-harness setup a separately reviewed action.
5. Inspect the smallest relevant source surface. Before using Codebase Memory graph evidence, run `mcp-lab --root <MCP-Lab-root> codebase status <workspace-id> --coverage-path <relevant-path> --require-fresh`; reindex if stale. OpenSpec and every other file/process adapter must also use a registered workspace ID, never an arbitrary path. Use source and tests directly whenever the receipt or requested coverage is missing.
6. Use Superpowers skills when they are installed in the selected agent harness. If they are unavailable, follow the corresponding engineering practice directly and never claim that a skill was invoked.

## Autonomous ChatGPT developer workflow

When ChatGPT is connected to the canonical MCP Lab server, the user supplies a natural-language request; ChatGPT owns the engineering orchestration. Do not ask the user to manually create Beads tasks, OpenSpec changes or Codebase Memory indexes for routine work.

Use the full MCP connection for source-file reads and engineering mutations. Restricted read-only and project-management connections retain workspace Git metadata and other bounded reads, but source-file content reads are denied; project-management additionally permits only catalog-scoped project attachment. A permission denial is not evidence that a file is missing, and must never be bypassed with arbitrary host access.

1. Select the registered workspace with `workspace_list`. On interface v13 or later call `dev_workspace_context` with the full UUID. Inspect Git status and the listed instructions, README and manifests. Follow [agent navigation](docs/agent-navigation.md). For older servers use the underlying discovery tools directly.
   Before starting duplicate work, inspect `unfinished` and page `dev_queue(view="unfinished")` for that workspace. Open one private `dev_session_open` per chat. Recover matching work with `dev_context` and `dev_claim`. If busy, respect the lease and retry after expiry. Never ask a user to copy tokens, drafts or notes across chats. Save progress and the current unified diff through `dev_handoff(action="save")` at each milestone. Renew long idle intervals with `dev_heartbeat`. Release on a planned stop. Integrate separate approved runs with `dev_publish_preview(combine_with=...)` and verify the resulting proposal as new work.
2. Check Codebase Memory receipt status and coverage before making workspace changes. If fresh, use Scout search/trace. If missing or stale and the checkout is clean, index the exact Git HEAD before authoring OpenSpec artifacts. If already dirty, do not overwrite or index it; use direct source reads and preserve every user change.
3. Search native Beads tasks for a matching open issue. On v13 use `dev_task_search(limit=0, brief=true)` for inventory or page by offset. Follow typed dependencies and dependents via `dev_context`. Check GitHub repository `has_issues` before optional issue lookup and keep PR and CI reads independent. Reuse it when appropriate; otherwise create one with a stable idempotency key. If search/list reports that a workspace has no initialized Beads store, create the first task: the native adapter provisions the private external store automatically. Never create `.beads` inside the source checkout or make the checkout writable to initialize task tracking. Break multi-step work into native Beads tasks and dependencies. Update status/priority/title/description with the expected current status and assignee. Only the verified completion operation may close the task.
4. Discover the pinned Superpowers catalog and read the relevant skill content before claiming to apply it. Skill content is inert instruction text, never an executable command. If the required skill is not available, follow the corresponding engineering practice and state that the upstream skill was not loaded.
5. For significant architecture, multi-module or contract work, retrieve OpenSpec creation instructions, create a change, author proposal/design/tasks/spec delta through allowlisted artifact writes, and run strict native validation. Check workspace_metadata_status first. Existing local trees may make the checkout dirty. Private OpenSpec artifacts stay in MCP Lab state. Never copy those into source or index a dirty checkout. Do not create ceremony for a trivial isolated edit. Archive only after implementation, validation and explicit confirmation.
6. Inspect source files with dev_read_file. Default to committed HEAD. Use worktree mode only when the task specifically requires modified or untracked content; never read credentials, ignored files or control directories.
7. Discover operator-approved test profiles with dev_test_profiles and claim the Beads task using only a profile_id through dev_claim. Never supply worker images, check commands, executors or local patch paths from model input. Submit a unified diff as content through dev_submit_patch and let Broker/Worker verify implementation in a disposable checkout. Do not make implementation edits directly in the user's source worktree; include only intended project-local OpenSpec changes in the candidate patch. Keep private specifications separate and reference the change by name.
8. Run dev_review against the verified tree and inspect dev_publish_preview. Before any publication write, show the preview and obtain explicit user confirmation.
9. Choose exactly one publication path. For a GitHub-bound workspace, call dev_publish_export with the current attempt token and confirmed=true. Use the connected GitHub integration (not the network-isolated MCP Core) to fetch the bound repository's default branch and require its head to equal the exported base commit; create the tree from exported file operations, require the GitHub tree SHA to equal the verified tree, create the deterministic branch and Draft PR, then record it with dev_record_publication and confirmed=true. For a local-only workspace, call dev_publish_local with the current attempt token and confirmed=true. The host broker creates a deterministic local branch/commit whose parent is the recorded base and whose tree equals the verified tree. It uses a temporary Git index and never changes the user's current worktree or index; it refuses a moved HEAD or candidate paths overlapping dirty, untracked or ignored user data. Never apply patches directly to the user's worktree. If a base moved, tree hashes differ, a branch conflicts, or local data overlaps, stop without publishing.
10. Update the Beads task and OpenSpec artifacts with the run ID, base commit and verified tree. Beads completion records all three. Complete Beads only after verification and approved review. Keep ROADMAP.md current.

The canonical tool surface is defined by src/mcp_lab/server.py and its full/read-only tool-set tests. A separately installed Home Lab service or connector is not an MCP Lab source of truth and must not be used to qualify this workflow.

## Safe implementation

- Treat `mcp_lab.components.load_manifest` as the validated manifest boundary; do not call `validate_manifest` again on its detached result.
- Prefer existing upstream components over new internal implementations.
- Keep one canonical executable MCP tool surface; do not create a parallel registry.
- Use fixed executables and structured argv for subprocesses. Never accept arbitrary shell command strings.
- Reuse `mcp_lab._process.run_bounded_process` for native process supervision; do not create per-adapter selector, timeout or process-group implementations. The shared runner terminates pipe-holding descendants promptly when the native leader exits.
- Reuse `mcp_lab.state.resolve_workspace` for registered-root validation; do not duplicate workspace lookup/path-canonicalization logic in adapters.
- Preserve Beads lock order: shared state maintenance barrier, then per-workspace lock. First external initialization takes the workspace lock exclusively and writes its owner-only readiness receipt only after validating embedded Dolt/config; native readers/writers hold the workspace lock shared. Backup/restore take the maintenance barrier exclusively. Read-only lookup may open an existing lock with `create=False`, but must never create lock/store state for an uninitialized workspace.
- Keep fixed argv, registered-workspace validation, environment allowlists, timeout budgets, output limits and domain-specific error mapping in each adapter.
- Scope file access to explicitly selected workspaces and reject traversal and symlink escapes.
- Keep secrets out of Git, logs, test fixtures and generated artifacts.
- Never add raw Docker socket, unrestricted shell, root or host-network access to the Core.
- Require named operations and explicit confirmation for privileged or destructive infrastructure actions.
- Never claim an install, index, test, deployment or update succeeded without actual evidence.

## Completion and roadmap

A task is complete only with the required tests, a source commit, OpenSpec verification/archive where applicable, and verification evidence linked from the change or PR.

Update root ROADMAP.md after every project work session. Keep it focused on milestone status and active work.

### Rollout of verified changes

Ask which CI environment to use when the request leaves it open. Local checks can qualify a trusted checkout. A GitHub release also requires successful CI and secret scanning on the exact PR head and merged default branch. Track each configured surface separately.

1. **Local** — verify the committed revision in the registered checkout.
2. **GitHub** — confirm the PR was merged and the required checks passed on the resulting default branch revision.
3. **Production** — from a separate operator process on the deployment host, run the confirmed, revision-bound Compose update. Retain the rollback image and snapshot. Verify the running build SHA, Core readiness, Broker health and exposed tool catalog.

Report the last evidenced stage for each run. Keep an unknown merge or deployment explicitly unknown. Record the image ID, build SHA and backup receipt in the private operator log and reference the receipt in ROADMAP.md.

## Qualification evidence

Use the pinned component manifest for artifact identity and the root roadmap for verification and remaining acceptance. Installing a candidate does not qualify or activate it. Keep native scratch tests separate from engineering task state.
