# MCP Lab — Target Architecture

**Status:** Standalone greenfield product in active implementation.  
**Decision records:** ADR 0008, ADR 0009, ADR 0010, ADR 0011, ADR 0012, ADR 0013, ADR 0014, ADR 0016, ADR 0017, ADR 0018, ADR 0020 and ADR 0021.

## 1. Objective

Build the smallest self-hosted platform that provides one coherent MCP product surface, manages the mandatory Developer Ecosystem, and adds safe infrastructure capabilities without duplicating upstream systems or inheriting a legacy control plane.

## 2. Deployment shape

~~~text
                  AI clients
           ChatGPT / Codex / MCP agents
                    |       |
            official tunnel  stdio / SSH stdio
                    |       |
                    +--- MCP Lab Core ---+
                         |               |
                   product tools    bounded adapters
                         |               |
                local state/config   native upstreams
                policy / lifecycle   Beads / OpenSpec
                audit / recovery     Codebase Memory
                                     Superpowers (agent-side)
~~~

This is a logical diagram, not a service decomposition. The default Core is one process. Split a process or container only for a real dependency, state or privilege boundary.

## 3. Product ownership and independence

MCP Lab is its own self-hosted control plane and the complete replacement for the previous Home Lab product. It must install, configure, diagnose, update, back up and recover itself without a preinstalled Home Lab or another host-management product.

Its authorities are explicit:
- Git/GitHub own source history and remote collaboration.
- MCP Lab owns installation state, workspace metadata, configuration, profiles, component lifecycle, policy, health, audit, backup and recovery.
- Beads/Dolt own engineering tasks and dependencies after MCP Lab bootstraps its own workspace.
- OpenSpec owns change specifications and lifecycle.
- Codebase Memory owns its derived code graph; MCP Lab owns freshness receipts and access gating.
- Superpowers provides agent-side skills and methodology.

Do not call an installed Home Lab AI-dev service, project registry, API, connector or daemon, and do not infer project state from it. Existing installations may be used as ordinary development hosts only when explicitly selected; they are never runtime dependencies or sources of truth. Any migration/import from them is a separate, optional, user-directed operation.

## 4. MCP Core and local CLI

The first-party server uses the official MCP Python SDK 2.3.0 and starts over stdio. Its actual implementation is the only source of truth for the public MCP tool surface. Do not create a parallel generic tool registry or duplicate JSON Schema implementation.

The current MCP tools are:
- lab_status — reports Core readiness, local-state readiness, registered workspace count and Developer profile qualification.
- developer_components — reports the four upstream candidates and their qualification state.
- workspace_list — lists only explicitly registered workspace metadata.
- workspace_register — registers one operator-selected existing absolute directory.
- codebase_search — invokes only the upstream Scout search operation, scoped to receipt-verified repository-relative files.
- codebase_trace — invokes only the upstream Scout trace operation and labels its output navigation-only.

The installed mcp-lab CLI provides status, component inventory/install, Developer bootstrap, explicit workspace add/list and canonical STDIO server startup. It is the local operator interface, not a second registry or execution engine.

Workspace registration stores only a canonical path and small metadata record. It does not scan the host, inspect project contents, run Git, invoke an upstream tool or contact an external service. No project is automatically registered.

## 5. Native Developer Ecosystem and artifact lifecycle

- **Beads:** invoke bd with fixed operation mappings and explicit project cwd. Use embedded Dolt for the default single-writer workflow; consider Dolt server mode only after concurrency measurements. Use beads-mcp only when the client cannot run the CLI.
- **OpenSpec:** use the standalone upstream Linux binary and native change lifecycle. Do not install Node solely for OpenSpec when using the official standalone binary.
- **Codebase Memory:** use the upstream portable binary/CLI and native MCP server. Expose only the `scout` profile to agents; keep indexing and maintenance in an explicit one-shot lifecycle with `CBM_ALLOWED_ROOT` restricted to the selected workspace. Keep cache/runtime state outside Git and disable watchers and automatic indexing. MCP Lab owns an atomic receipt binding the registered workspace root, exact Git revision, clean-tree state, installed binary identity and verified coverage paths; the upstream `index_status` Git context is live context, not proof of the revision that produced the graph. Every graph request resolves one registered workspace, rechecks that its root is still a real non-symlink directory, validates coverage paths once and reuses the allowlisted process environment. Coverage is checked in one bounded native call (maximum 128 paths). Search is restricted to receipt-verified repository-relative files and must preserve upstream pagination/completeness metadata after filtering; trace is navigation-only and cannot serve as source evidence without a follow-up search. Native operations use bounded timeouts/output and own a dedicated process group so descendants cannot outlive a failed or completed adapter request. Receipt/state files and directories use no-follow access, strict owner/mode/schema checks and bounded reads; Git snapshot commands disable repository-configured fsmonitor execution.
- **Superpowers:** install the upstream plugin/skills in supported agent harnesses. It is not a daemon or an MCP service.

The project-local artifact installer downloads only pinned GitHub release assets, checks the expected byte size and SHA-256, rejects untrusted redirects and unsafe archive members, and copies only an allowlisted executable into a versioned state directory. A receipt records the installed artifact and binary identity. Installation is serialized per target and archive expansion is bounded in the parallel artifact PRs #48 and #57; those changes remain pending merge/hosted verification. Downloading is not activation or qualification; each component remains a candidate until its native workflow passes.

## 6. Bounded adapter contract

Every native CLI adapter must use a fixed executable and operation-to-argv mapping, explicit workspace cwd, environment allowlist, bounded timeout, output cap and cancellation. Codebase Memory and OpenSpec share the internal `mcp_lab._process` runner for concurrent stdout/stderr draining, deadlines, output caps and process-group cleanup. Adapters retain their own argument validation, workspace policy, environment allowlist, timeout budgets, output limits and domain-specific errors. The shared runner is not a shell API or a separate service. Caller input must never become a shell command string. Validate paths before process execution and reject symlink/path traversal escapes. Workspace registration is metadata only; every file/process operation must resolve a registered workspace ID and revalidate that its canonical root still exists and has not been replaced by a symlink.

### OpenSpec lifecycle

OpenSpec remains the authoritative specification engine. MCP Lab exposes only fixed native list, show, strict-validate and explicitly confirmed archive operations for a registered workspace ID. The shared `resolve_workspace` helper validates the canonical, non-symlink root for both Codebase Memory and OpenSpec. The adapter verifies the pinned binary receipt and delegates process supervision to the shared `mcp_lab._process` runner; it does not expose arbitrary arguments, shell passthrough, `openspec init/update` or `--no-validate`.

## 7. State ownership

| State | Authority |
|---|---|
| Tasks/dependencies | Beads / Dolt |
| Specs/change artifacts | OpenSpec files + Git |
| Code graph/index | Codebase Memory |
| Agent methodology | Superpowers |
| Source history | Git |
| Remote collaboration | GitHub |
| Workspace registry and small lifecycle metadata | MCP Lab local SQLite state |
| Downloaded component binaries and receipts | MCP Lab project-local component state |
| Codebase Memory index receipts and lock files | MCP Lab project-local state; directories 0700 and files 0600 |
| Secrets | Supported secret files/references outside Git |

The workspace database defaults to XDG_STATE_HOME/mcp-lab/state.sqlite3, or ~/.local/state/mcp-lab/state.sqlite3 when XDG state is unset. MCP_LAB_STATE_DIR can explicitly override the directory and must be absolute. The state directory and database are owner-only (0700/0600). The database is embedded in the Core process; no database server, Home Lab service or external registry is required. The initial schema stores workspace IDs, display names, canonical directory paths and creation timestamps only. It does not store project contents or secrets.

Downloaded component binaries and installation receipts remain in project-local ignored state under the selected MCP Lab root. No downloaded binaries, caches or model artifacts are committed to Git.

No central database service is required for v1.

## 8. Connectivity

The official OpenAI tunnel-client owns tunnel authentication, polling, queueing and response delivery. MCP Lab must not reimplement those protocols. The first target is stdio. Qualify the exact tunnel-client version and ChatGPT connector behavior before selecting multi-channel composition. Long-running work must be asynchronous or split into bounded job/status/result operations.

Local agents should connect directly over stdio where possible. Remote agents use SSH stdio. Streamable HTTP is deferred until a concrete client requirement exists.

## 9. Infrastructure boundary

Start with read-only diagnostics and SSH to explicitly configured hosts. Docker inventory must use a restricted read-only API boundary or remote Docker context over SSH. Never mount the raw Docker socket into Core. Privileged mutations require named allowlisted operations, separate privilege boundary, explicit confirmation and audit.

## 10. Performance and reliability

Measure the real product: cold startup, MCP initialize/list/call latency, RSS, idle CPU, native CLI startup/call overhead, indexing duration/freshness, concurrent agents, tunnel deadlines and recovery. Do not use legacy migration scan metrics as product performance evidence.

The workspace registry uses the Python standard-library SQLite driver, indexed uniqueness constraints and short transactions. It avoids an extra service, network hop and third-party persistence dependency. The database is opened per operation with a bounded busy timeout and closed immediately; no long-lived connection pool or background watcher is required.

## 11. Current implementation boundary

Implemented in source: one SDK-backed stdio Core; local CLI; pinned component manifest; checksum-verified project-local artifact installer; wheel manifest packaging; MCP Lab-owned local workspace registry; explicit workspace add/list; candidate component inventory; Codebase Memory indexing/status with an atomic exact-revision receipt and coverage check; bounded OpenSpec list/show/strict-validate/archive adapter (PR #91); in-process, CLI and stdio tests.

OpenSpec lifecycle is implemented in PR #91, stacked on the shared runner in PR #75, but remains unqualified until exact-head CI verifies strict validation and the scratch archive lifecycle. Other unqualified areas include the canonical Beads workspace, incremental reindex/rebuild/recovery, Superpowers skill discovery, component activation/update/rollback, Docker packaging, tunnel integration, workspace-scoped developer tools and infrastructure operations. Clean-room AMD64/ARM64 and performance acceptance remain open.

