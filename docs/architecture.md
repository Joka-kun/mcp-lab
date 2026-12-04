# MCP Lab — Greenfield Architecture

**Status:** target architecture accepted for implementation; product runtime not yet qualified.

## 1. Decision

Build MCP Lab as a **small modular monolith with one canonical MCP Core**, native upstream developer tools and explicit execution/security boundaries.

The Core is the product's MCP server and capability facade. It is not a generic MCP gateway or a second implementation of upstream products. It owns only MCP Lab-specific concerns: tool contracts, authorization, validation, bounded execution, audit, configuration, capability readiness and lifecycle.

Use mature upstream CLIs/APIs for task management, specifications and code intelligence. Use Superpowers as agent-side skills. Do not run these projects as permanent services unless their native lifecycle requires it.

## 2. Target topology

~~~text
ChatGPT
  |
  | official OpenAI tunnel-client (outbound HTTPS)
  v
+-----------------------------------------------------+
| MCP Lab Core — one canonical MCP server             |
| Protocol / schemas / authorization / audit          |
| Configuration / readiness / capability lifecycle    |
| Bounded argv runner / workspace and secret policy   |
|                                                     |
| Developer adapters                                  |
|   Beads CLI ----------- native Dolt task database   |
|   OpenSpec CLI -------- project specification files |
|   Codebase Memory CLI - native SQLite code graph    |
|   Superpowers --------- agent-side skills/plugins   |
|                                                     |
| Infrastructure capabilities                         |
|   scoped files / Git / Linux probes                 |
|   named Docker operations / verified SSH helpers    |
+-----------------------------------------------------+
  ^
  +---- local agents over MCP stdio
  +---- remote agents over SSH stdio

Separate privilege boundary:
  host helper / remote helper
  fixed named operations only; no generic shell or broad Docker socket
~~~

The Core is the single product endpoint. It calls native CLIs using fixed executable paths and validated argv arrays. It does not proxy an entire upstream MCP catalogue or reimplement upstream algorithms. Codebase Memory's CLI exposes its native indexing/query tools directly, so a second MCP server or generic MCP federation layer is not required for the initial product.

## 3. Component ownership

| Component | Authoritative responsibility | MCP Lab responsibility |
|---|---|---|
| Beads | Task records, dependencies, blockers, readiness, claims and task history | Install/pin/verify the CLI; initialize its state; expose narrowly scoped task operations; back up and restore its data |
| OpenSpec | Requirements, change proposals, design/tasks artifacts, validation and archive | Install/pin/verify CLI and agent workflows; keep the project OpenSpec tree valid |
| Codebase Memory | Indexing, code graph, structural search, traces, impact and coverage | Install/pin/verify native binary; scope its roots/cache; enforce revision freshness before trusting results |
| Superpowers | Engineering skills and agent methodology | Pin upstream revision; install/discover skills for supported agent harnesses; verify availability |
| Git | Authoritative source history and commits | Provide safe project-scoped Git workflows and commit evidence |
| GitHub | Collaboration, pull requests, CI and remote repository | Connect through supported credentials and APIs |
| MCP Lab Core | Product-specific protocol, authorization, integration and lifecycle | Own only the glue and product capabilities |

No other database or task/specification engine is introduced.

## 4. Runtime and deployment boundaries

### Core profile

- One Python MCP server using the official MCP Python SDK.
- Official OpenAI tunnel-client as a separate process/container when ChatGPT connectivity is enabled.
- MCP stdio for local agents; SSH stdio for remote agents.
- No public inbound MCP port by default.
- No database, Redis, broker, generic gateway or UI in the Core.

### Developer profile

The Developer profile must install and support Beads, OpenSpec, Codebase Memory and Superpowers as first-class components.

- Beads, OpenSpec and Codebase Memory are installed as pinned native binaries/CLIs.
- Superpowers is installed through supported agent plugin/skill mechanisms or an exact pinned project-local checkout.
- The Core invokes CLIs through a bounded runner. The runner uses argv arrays, fixed working directories, environment allowlists, timeouts, output limits and cancellation.
- No arbitrary command string or shell interpolation is accepted.
- Developer tools are isolated from the minimal Core image so their size and dependencies do not inflate the base runtime.

### Infrastructure profile

- Read-only diagnostics are the default.
- Host mutations run only through a separately scoped helper with named operations.
- Docker read-only inspection must not grant a general-purpose Docker API to the Core. Mutating Docker operations use a narrowly allowlisted helper and explicit confirmation.
- SSH verifies host keys and uses named remote operations or a forced-command helper; generic remote shell is not exposed as a tool.
- Filesystem operations are confined to an explicitly selected workspace.

Process boundaries are introduced only for real isolation, lifecycle or privilege needs. A component being a separate package does not justify a separate service.

## 5. Component storage and lifecycle

| State | Owner and location | Rules |
|---|---|---|
| Beads database | Beads-owned state under the MCP Lab state root | Embedded Dolt by default; local writes serialized; optional Dolt server mode only when multi-writer concurrency requires it |
| OpenSpec | `openspec/` in Git | Plain project artifacts; change folders are archived only after verification |
| Codebase Memory graph | Codebase Memory-owned SQLite cache under the state root | Never treated as source truth; no graph artifact committed on every index refresh |
| Superpowers | Pinned upstream skill/plugin installation | No daemon; per-agent installation and discovery |
| MCP Lab config/state | Project-local `.state/` | Restrictive permissions; reproducible backup/restore |
| Secrets | Project-local `.secrets/` or an explicit secret provider | Never committed, logged, copied into images or passed to local agents unnecessarily |

Every component has its own pinned version, artifact identity, verification, health check, update and rollback path. A component update must not force an unrelated component update.

## 6. Developer workflow and concurrency

1. Create/claim the task in Beads.
2. Create or update the OpenSpec change and acceptance criteria.
3. Establish the exact Git revision and run a successful fresh Codebase Memory index.
4. Check index status, Git SHA, scope and coverage before using graph results.
5. Apply relevant Superpowers skills: brainstorming/design, writing-plans, TDD, systematic-debugging, code review and verification-before-completion.
6. Implement in a task-scoped Git branch/worktree.
7. Run tests, static checks and security checks.
8. Commit the source change.
9. Re-index the resulting commit and verify coverage/freshness.
10. Verify and archive the OpenSpec change.
11. Close the Beads task with commit and test evidence.
12. Update ROADMAP with the verified milestone.

Beads' default embedded Dolt store is single-writer. MCP Lab serializes local task mutations; the optional Beads server mode is evaluated only if measured concurrency requires multiple concurrent writers. Agents use isolated worktrees; Codebase Memory worktree indexing is explicit.

## 7. Codebase Memory freshness contract

An `index_status` response alone does not prove that the graph was produced from the reported Git revision.

For any result used to justify a code change:

1. Resolve and record the exact Git commit.
2. Prefer a clean detached checkout of that commit for deterministic indexing.
3. Run a successful `index_repository` operation for that checkout.
4. Verify the returned index operation succeeded.
5. Check `index_status` for the expected project root and Git SHA.
6. Run `check_index_coverage` for the relevant files/scope.
7. If freshness or coverage is unknown, stale or partial, read the source directly and do not claim graph-backed coverage.
8. After implementation, repeat the index/coverage checks against the resulting commit.

Use Codebase Memory's own SQLite store and native CLI. Keep its cache under MCP Lab state, restrict `CBM_ALLOWED_ROOT` to the selected workspace, and do not enable repository-persisted graph snapshots by default.

## 8. MCP and client integration

- MCP is the primary interaction protocol.
- Use the official MCP Python SDK, currently pinned as a candidate at 2.3.0, which supports the 2026-07-28 protocol revision and earlier revisions.
- The canonical MCP server owns MCP Lab tool schemas and invocation policy.
- The official OpenAI tunnel-client owns ChatGPT tunnel authentication, polling and response delivery.
- Local agents connect over stdio. Remote local agents use SSH stdio.
- Streamable HTTP is added only when a real client cannot use stdio/SSH stdio; if added, it is authenticated and bound to a controlled interface.
- Do not build a second MCP gateway or a parallel tool registry.

## 9. Security model

- Least privilege and read-only-by-default capabilities.
- Per-capability authorization and explicit confirmation for destructive operations.
- No unrestricted shell, root container, privileged mode, host networking or unrestricted Docker socket in Core.
- Fixed executables and argv arrays; never construct shell command strings from tool input.
- Bounded process deadlines, output sizes and cancellation.
- Secret isolation and redaction.
- Workspace path confinement, descriptor-relative operations and symlink/path-traversal protection.
- SSH host-key verification.
- Audit records for mutating operations.
- Non-root containers, read-only root filesystem where practical, dropped capabilities and no-new-privileges.
- Backups and rollback for stateful components.

## 10. Ready-made alternatives

Adopt the four mandatory upstream projects, the official MCP SDK, official tunnel-client, Docker Compose, Git and OpenSSH.

Do not add Docker MCP Gateway, MCPHub, ToolHive vMCP, ContextForge or agentgateway to the default single-operator installation. They solve broader multi-server federation/governance problems and add another runtime/control plane. Re-evaluate only if an acceptance test demonstrates a requirement the native CLI adapters and single Core cannot meet.

## 11. What is implemented versus planned

The current branch has a Docker/Compose and operator-CLI scaffold with secret isolation and repository-contract CI. It does not yet implement this target architecture. The four upstream components are release candidates in `versions/components.lock.json`, not installed or qualified MCP Lab components.

The legacy migration pipeline, old 41/42-tool contract and historical runtime snapshots are not greenfield acceptance criteria. Reuse an existing file only after demonstrating a current requirement and verifying its dependencies.

## 12. Acceptance evidence

- Clean-room install on supported Linux architectures.
- MCP protocol tests with ChatGPT tunnel and local stdio clients.
- Real Beads task/dependency/claim/close workflow.
- Real OpenSpec proposal, validation, implementation and archive workflow.
- Real Codebase Memory indexing, graph queries, coverage and revision freshness.
- Real Superpowers discovery and skill use in supported agents.
- End-to-end MCP Lab change using all four components.
- Host diagnostics, safe Docker read-only operations, scoped files and verified remote connectivity.
- Independent component updates, backups, restore and rollback.
- Security tests, regression tests, CI and repeatable performance baselines.

See [ROADMAP.md](../ROADMAP.md) for the current state and next actions.
