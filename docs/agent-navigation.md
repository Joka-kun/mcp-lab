# Connecting an agent to MCP Lab

Start with `lab_status` and `workspace_list`. Match the intended label and path, then pass the full workspace UUID to `dev_workspace_context`. The catalog is shared across access profiles. Read `access_profile` before selecting any action. Registration and initialization never scan project contents.

```mermaid
flowchart TD
    W[workspace_list] --> C[dev_workspace_context]
    C --> G[Git HEAD and entry points]
    C --> B[Beads ready work and dependencies]
    C --> S[OpenSpec changes and requirements]
    C --> Q[dev_queue and run handoff]
    G --> R{Clean and exact coverage verified?}
    R -->|yes| M[Scout search and trace]
    R -->|no| F[Authorized source reads]
    B --> T[dev_context for task]
    T -->|open blocking prerequisite| T
    T -->|ready| P[Check owner and approved profile]
    S --> P
    Q --> P
    P --> V[Claim, submit and review]
    V --> D[Preview and request publication approval]
```

## Read a workspace

1. Read the returned `entry_points` in order with `dev_read_file` at HEAD. They are tracked regular files selected from common instructions, guides, manifests and build files. Full access is required. A missing entry can mean the checkout lacks a file or the profile omits source navigation. Use `dev_git_status` for change details. Preserve worktree edits.
2. Check `projects`. An empty list means no binding. If multiple projects match, resolve the intended project before claiming work. A project ID cannot substitute for the workspace UUID.
3. Read the Beads and OpenSpec sections. Each previews ten items and indicates more. Use `dev_tasks` for the native ready list and `openspec_list` for all changes. Inspect the selected requirements through `openspec_show`. Read-only OpenSpec may still be readable. An unavailable store or failed read gives no evidence that work is absent.
4. For code dependencies pass exact relative paths in `coverage_paths`. Only use Scout on verified coverage. Locate symbols with `codebase_search`, inspect callers and callees with `codebase_trace`, then resolve paths and confirm behavior in source and tests. On a clean checkout with a missing or stale receipt, a full connection can call `codebase_index` with the observed `expected_head_sha`. Refresh context afterward. On a dirty checkout preserve changes and use authorized reads. No agent needs to initialize a store to inspect a project.

Scout accepts up to 128 covered files at a time. Search returns at most 500 native results per page. Reuse `graph_result.next_offset` until null, including when the current page is empty after coverage filtering. Trace follows up to 15 levels and returns at most 5,000 nodes. All of these ranges are visible in the MCP schema.

## Follow real work

Use `dev_task_search(workspace_id, limit=0, brief=true)` for a compact inventory including closed tasks. Positive counts have no application ceiling. The default page contains 20 rows. Keep query and mode fixed, add the number of returned rows to `offset` and stop at a short page. Restart if tasks change during traversal. Native process byte and time budgets still apply. For an oversized result use compact rows, narrow the query and fetch individual details.

Call `dev_context(target=task_id, workspace_id=...)`. In `task.dependencies` a link of type `blocks` identifies a prerequisite. In `task.dependents` it identifies downstream work. Follow IDs in the same workspace, keep a visited set, and retain the edge type. A related issue is not necessarily a blocker. Use native readiness to decide what to claim. Read long requirements with the text cursor. If a run exists, call `dev_context` with its run ID and follow `handoff.tool`. Keep one private session per chat. Never copy a token into task notes.

Inspect `dev_queue(workspace_id=...)` before duplicating work. Stale candidates require reconciliation. A published tree can still be awaiting merge. Establish merge and deployment from their own evidence. GitHub Issues is optional. Check `has_issues` before fetching external reports. Query PRs and CI independently. The operator CLI returns a disabled status when Issues is off.

For new ready work choose an operator-approved profile and use `dev_claim`, `dev_submit_patch`, `dev_review` and `dev_publish_preview`. Request explicit approval for publication. Production requires separate approval. Use [the delivery procedure](mcp-workflow.md) for the recorded tree and CI checks.

## Source map for maintainers

| Responsibility | Entry points | Authority or boundary |
| --- | --- | --- |
| Initialization and routing | server.py, agent_context.py | One SDK catalog. Orientation composes reads only after selection. |
| Identity and files | state.py, projects.py, workspace_files.py, workspace_metadata.py | Registered roots, Git objects, explicit access profiles |
| Task selection and ownership | beads.py, developer.py | Native Beads readiness, session, lease and attempt |
| Requirements and graph | openspec.py, spec_storage.py, codebase.py | OpenSpec history and revision-bound Scout coverage |
| Execution and review | orchestrator.py, run_store.py, broker.py, docker_worker.py | SQLite journal, isolated work and reviewer |
| Publication and checks | integration.py, delivery.py, ci.py | Approved tree, publication receipt and external checks |
| Operator recovery | backup.py, store_migration.py, deploy.py | Maintenance barrier, backup validation and separate restore consent |

The local review for `onboard-workspace-agents` inspected all top-level Python modules, the SDK catalog, native component contracts, project dependencies, CI and Compose entry points. Module-level imports form an acyclic graph. Deferred calls still cross module boundaries in Beads and orchestration, Git and Broker, diagnostics and status, and the SSH dispatcher. Keep client/server and operator paths distinct when modifying these pairs. The shared process runner handles bounded work. Interactive log following and the worker bootstrap have separate streaming and process lifetimes. Regression coverage lives in `tests/test_agent_orientation.py`, `tests/test_integration_beads.py`, `tests/test_server.py` and the CI inventory and Scout smoke checks.
