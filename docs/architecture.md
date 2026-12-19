# MCP Lab — Target Architecture

**Status** Standalone product with a deployed Compose runtime.
**Decision records:** ADR 0008, ADR 0009, ADR 0010, ADR 0011, ADR 0012, ADR 0013, ADR 0014, ADR 0016, ADR 0018, ADR 0021, ADR 0022, ADR 0023, ADR 0024, ADR 0026, ADR 0027 and proposed ADR 0028.

## 1. Objective

Build the smallest self-hosted platform that provides one coherent MCP product surface, manages the mandatory Developer Ecosystem, and adds safe infrastructure capabilities without duplicating upstream systems or inheriting a legacy control plane.

## 2. Deployment shape

~~~text
AI clients (local stdio, SSH stdio or official tunnel)
    |
    v
Core (mcp) ------> local registry and native adapters
    | private Unix socket
    v
Broker (broker) -> configured Docker daemon -> isolated Workers
~~~

[Compose](../compose.yaml) runs Core and Broker from the same image revision.
Core owns the MCP catalog, access policy, workflow queue and execution journal.
Clients start a stdio session with
`docker compose exec -T mcp mcp-lab server run`. Core has no Docker socket.

Broker runs as a separate non-root service. It authenticates Core over a
`0600` Unix socket with `SO_PEERCRED` and enforces worker image allowlists,
resource limits and checkout provenance independently of the Core queue.
Workers are short-lived containers using staged checkouts. Core and Broker
bind state and project directories at the same absolute paths so the daemon
can resolve Worker bind sources.

Only Broker mounts the configured Docker socket. The generic deployment defaults
to `/var/run/docker.sock`; a rootless daemon is an explicit
[configuration](../CONFIGURATION.md#compose-overrides) choice. Qualify rootless
identity mapping and socket access across daemon restarts on the target host.
Local Git publication also requires narrowly scoped Git metadata permissions.
Broker execution is mandatory and fails closed in production; direct Docker
execution is for explicit local development only. See [ADR 0027](adr/0027-hardened-execution-boundaries.md),
[proposed ADR 0028](adr/0028-docker-only-rootless-broker-sidecar.md), the
[OpenSpec design](../openspec/changes/archive/2026-12-11-harden-execution-boundaries/design.md)
and [Broker execution](execution-broker.md).

The host launcher [`./mcp-lab`](../mcp-lab) provisions a machine-local CLI with
`uv` and runs the [Compose lifecycle](../INSTALL.md#lifecycle-commands).
Core, Broker and Workers are containerized; the installer does not install
the legacy host Broker service. The [host terminal](host-terminal.md) and
[private owner updates](self-update.md) are separate, optional host integrations.

## 3. Product ownership and independence

MCP Lab is its own self-hosted control plane and the complete replacement for the previous Home Lab product. It must install, configure, diagnose, update, back up and recover itself without a preinstalled Home Lab or another host-management product.

Its authorities are explicit:
- Git owns source history. The roadmap and OpenSpec track development of the MCP Lab repository itself. In projects managed by MCP Lab, Beads owns tasks and dependencies. SQLite stores execution history and workspace metadata.
- MCP Lab owns installation state, workspace metadata, configuration, profiles, component lifecycle, policy, health, audit, backup and recovery.
- OpenSpec owns change specifications and lifecycle.
- Codebase Memory owns its derived code graph; MCP Lab owns freshness receipts and access gating.
- Superpowers provides agent-side skills and methodology.

Do not call an installed Home Lab AI-dev service, project registry, API, connector or daemon, and do not infer project state from it. Existing installations may be used as ordinary development hosts only when explicitly selected; they are never runtime dependencies or sources of truth. Any migration/import from them is a separate, optional, user-directed operation.

## 4. MCP Core and local CLI

The first-party server uses the [locked MCP Python SDK](../pyproject.toml) over
stdio. The [server implementation](../src/mcp_lab/server.py) registers one
catalog for full, read-only and project-management connections. Permission
checks run on each call; [contract tests](../tests/test_server.py) pin the
catalog and its authority boundaries. Use `lab_status.mcp_interface_version`
to identify the running catalog rather than maintaining a second tool inventory.

The tool surface is organized into a few domain families:
- Core status, component inventory and bounded host diagnostics.
- Explicit workspace/project discovery, attachment and metadata.
- Native Developer Ecosystem operations: Beads tasks and ownership, workspace Git/files, OpenSpec lifecycle, Codebase Memory and Superpowers skills.
- Isolated workflow execution: operator-approved profile discovery, claim, content patch submission, verification, independent review, preview, confirmed local Git branch publication, GitHub export and publication receipts.
- Typed infrastructure target discovery, policy evaluation, plan/confirm/execute and interrupted-run reconciliation.

The actual tool names, argument schemas and permission checks remain defined by the server implementation and its contract tests.

The installed mcp-lab CLI provides status, component inventory/install, Developer bootstrap, explicit workspace add/list and canonical STDIO server startup. It is the local operator interface, not a second registry or execution engine.

Workspace registration stores only a canonical path and small metadata record. It does not scan the host, inspect project contents, run Git, invoke an upstream tool or contact an external service. No project is automatically registered.

Project connections are explicit records over the workspace registry. Local connects an arbitrary Git root. GitHub records an owner and repository for remote reads without a clone. Hybrid ties the two identities to a selected Git remote, verifies its URLs locally and keeps local development independent of GitHub. All three are CLI entry points. GitHub remains the authority for remote metadata.

## 5. Native Developer Ecosystem and artifact lifecycle

- **Beads:** the native task and dependency authority for MCP Lab engineering and the local task provider for managed projects. Keep one isolated Dolt store per registered workspace: reuse `<workspace>/.beads` when present; otherwise provision an external `BEADS_DIR` under MCP Lab's owner-only state directory. Initialize external stores with the pinned Beads `--stealth` mode so the source checkout remains read-only and no repository hooks, agent files or Git metadata are changed. External first initialization uses an owner-only per-workspace `flock`; after `bd init` returns and the embedded Dolt directory/config validate, Core writes a private readiness receipt. Later writes use that receipt as a lock-free provisioning fast path, while valid legacy stores are upgraded under the lock without reinitialization. Provisioning and native reads/writes hold the shared state maintenance barrier; backup/restore hold it exclusively. Native readers and writers hold a shared per-workspace lock for the full CLI operation, while first initialization holds it exclusively. Read-only lookup opens an existing lock with `create=False`, so it waits for an active initialization without creating lock state for an uninitialized workspace. Partial stores and unsafe receipts fail closed. Disposable fixtures are reserved for artifact qualification.
- **OpenSpec:** use the standalone upstream Linux binary and native change lifecycle. MCP Lab exposes bounded list/show/strict-validate and explicitly confirmed archive operations for a registered workspace ID; the upstream binary remains authoritative for schemas, delta merging and archive semantics. The adapter rejects symlinked `changes/` and `specs/` roots for read operations, rejects symlinked/hard-linked archive and delta-spec targets, streams and caps archive delta-tree inspection at 4,096 entries and 32 directory levels, and compares deterministic filesystem-identity snapshots before and after binary lookup. Do not install Node solely for OpenSpec when using the official standalone binary.
- **Codebase Memory:** use the upstream portable binary/CLI and native MCP server. The agent-facing MCP channel MUST use --tool-profile=scout; do not expose all or analysis profiles because they include maintenance/trace-ingestion tools. Keep index_repository and other maintenance operations in a separate, explicit one-shot lifecycle path with CBM_ALLOWED_ROOT restricted to the selected workspace. Keep cache/runtime state outside Git and disable watcher, auto_watch and auto_index by default. Managed indexing accepts only an ID from MCP Lab's workspace registry, re-resolves its canonical path on every operation, and rejects deleted or symlink-replaced roots. Codebase Memory 0.12.1 verbose index_status reports live Git context, not the persisted SHA that produced the graph. MCP Lab stores a small atomic receipt (canonical workspace root, indexed Git SHA, clean-tree state, installed CBM version and artifact identity, index mode/time and verified coverage paths) under its own ignored .state/. The CLI freshness check rejects graph evidence when the current checkout or installed binary no longer matches. Receipt and lock files are opened with no-follow descriptors and checked for current-user ownership, regular-file type, bounded size and exact 0600 mode. State directories are verified through O_DIRECTORY/O_NOFOLLOW descriptors and use exact owner-only mode 0700. The complete receipt schema, timestamps, digests and verified relative coverage paths are validated; unknown fields fail closed. Git snapshot commands disable repository-configured fsmonitor execution. Do not duplicate the graph database. The Core routes graph access through a read-only Scout adapter. Every request resolves a registered workspace and verifies the exact revision, clean working tree, installed binary identity and requested file coverage. Search is restricted to exact verified paths; trace is navigation-only and cannot be used as source evidence without a follow-up search. Coverage requests are batched into one native `check_index_coverage` process for up to 128 paths during indexing and freshness validation, avoiding per-path subprocess overhead. Resolve each registered workspace once at the Core boundary and reuse its canonical identity for freshness checks; do not reopen the workspace registry in nested adapters. Import the adapter lazily for explicit indexing/graph calls so ordinary CLI status and MCP server initialization avoid loading it. Validate coverage paths once per graph request and reuse both the canonical path set and one prepared subprocess environment across freshness and graph operations.
- **Superpowers:** install the upstream plugin/skills in supported agent harnesses. It is not a daemon or an MCP service.

The project-local artifact installer downloads only pinned GitHub release assets, checks the expected byte size and SHA-256, rejects untrusted redirects and unsafe archive members, and copies only an allowlisted executable into a versioned state directory. A receipt records the installed artifact and binary identity. The operator-only `mcp-lab components health` command verifies that receipt and digest, then runs the component's fixed version probe through the shared process runner with a 15-second deadline and an 8 KiB output budget. Health is read-only and does not qualify a component; native workflow evidence remains required.

The [component manifest](../versions/components.lock.json) is the trust root for approved artifact versions and checksums. `mcp-lab components install --version` stages only a catalogued release; the SQLite active/previous record selects runtime identity only after an explicit activation and successful fixed health probe. SQLite is execution state, not authorization: callers match its version and digest against the manifest, and local receipts alone never authorize an older binary. The component lifecycle is implemented in the local API and CLI, with operator confirmation for activation and rollback; further native compatibility and upgrade recovery acceptance remains open.

Core `lab_status` and `developer_components` each use a combined inventory and
integrity scan. The [artifact layer](../src/mcp_lab/artifacts.py)
verifies binary SHA-256 digests and pinned Superpowers skill blobs. Qualification
is independent of integrity: the Developer Profile cannot be ready without
verified integrity. An unavailable check may report `not_checked`; it is not
the normal status result. Operator CLI inventory and Codebase Memory evidence
also verify binary digests. A bounded process-local cache may reuse a digest
only after file identity checks; it does not skip receipt or layout validation.

Newly installed binaries and receipts live under `<project>/.state/components/`,
independently of the SQLite registry. Bundled and valid legacy registry-side
payloads remain readable without automatic moves or deletion.

## 6. Bounded adapter contract

Every native CLI adapter must use a fixed executable and operation-to-argv mapping, an explicit registered workspace ID, environment allowlist, bounded timeout, output cap and cancellation. Codebase Memory and OpenSpec share the internal mcp_lab._process runner for concurrent stdout/stderr draining, deadlines, output caps and process-group cleanup. If a native CLI leader exits while a descendant retains an inherited pipe, the runner terminates the remaining process group immediately rather than waiting for the full operation deadline. Canonical workspace-ID resolution is centralized in mcp_lab.state.resolve_workspace; adapters must not duplicate canonical-root or symlink checks. Adapters retain their own argument validation, environment policy, timeout budgets, output limits and domain-specific errors. The shared runner is not a shell API or a separate service. Caller input must never become a shell command string. Validate paths before process execution and reject symlink/path traversal escapes.

## 7. State ownership

| State | Authority |
|---|---|
| Engineering tasks/dependencies in an attached project | One native Beads store per registered workspace; project-local when present, otherwise private external `BEADS_DIR` under MCP Lab state |
| Tasks for developing MCP Lab itself | Repository-managed Beads registry, seeded from `.beads/bootstrap.jsonl` |
| Orchestrator runs, attempts, leases and approval evidence | MCP Lab local SQLite execution journal |
| Specs/change artifacts | Existing local OpenSpec files in source Git or private Git at `specs/<workspace-id>` under the registry |
| Workspace identity | SQLite keeps the workspace UUID, current path, project link, available Git anchor and private OpenSpec binding. Confirmed repair retains IDs and prior execution evidence |
| Code graph/index | Codebase Memory |
| Agent methodology | Superpowers |
| Source history | Git |
| Remote collaboration | GitHub |
| Workspace registry and small lifecycle metadata | MCP Lab local SQLite state |
| Downloaded component binaries and receipts | MCP Lab project-local component state |
| Codebase Memory index receipts and lock files | MCP Lab project-local state; directories 0700 and files 0600 |
| Secrets | Supported secret files/references outside Git |

In Compose, Core and Broker share `registry/state.sqlite3` under
`MCP_LAB_STATE_ROOT` (default: `/var/lib/mcp-lab/.state`). See the
[deployment state layout](../CONFIGURATION.md#state-layout) for the adjacent
Broker data and sockets. Outside Compose, `MCP_LAB_STATE_DIR` overrides the
registry and must be absolute. Otherwise a source invocation uses
`<checkout>/.state/registry` if a checkout is selected, preserving an existing
legacy XDG registry until a local registry is selected. Invocations outside a
checkout use `${XDG_STATE_HOME:-$HOME/.local/state}/mcp-lab`.

The [SQLite registry](../src/mcp_lab/state.py) is owner-only and opened directly
by the runtime, with no database service. It stores workspace bindings,
workflow requests and execution evidence, component activation and infrastructure
metadata. Use `lab_status.schema_version` for the schema supported by the
running build and `state_status` for registry readiness.
Project source, installed binaries and graph data remain in their own stores.

## 8. Connectivity

The official OpenAI tunnel-client owns tunnel authentication, polling, queueing and response delivery. MCP Lab must not reimplement those protocols. The first target is stdio. Qualify the exact tunnel-client version and ChatGPT connector behavior before selecting multi-channel composition. Long-running work must be asynchronous or split into bounded job/status/result operations.

Local agents connect over stdio. For a first ChatGPT connection, bind the pinned OpenAI tunnel client to `mcp-lab server run --live-read-only`. For an explicitly trusted connection requiring write access, use `mcp-lab server run --live-writable`. The live read-only profile exposes the observer tools, while writable exposes the full catalog. The runtime key authenticates the host-side tunnel client. A ChatGPT custom MCP connection uses the associated Tunnel ID and its separately configured app permissions. Confirm real tool discovery and a call before marking the integration qualified. [OpenAI Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)

## 9. Infrastructure boundary

Core diagnostics describe the process namespace. The typed [infrastructure operations](infrastructure.md) use registered targets, grants and a SQLite action journal. Privileged and destructive actions require confirmation. [ADR 0026](adr/0026-unified-infrastructure-control-plane.md) describes the control plane.

The optional [Linux terminal](host-terminal.md) grants every trusted full client the selected user's operating-system authority. See [ADR 0029](adr/0029-linux-host-access.md). A full MCP connection addresses a configured Unix socket. The installation account can add a named SSH destination through the optional gateway. It verifies the login, stores the mapping privately and sends the same short-lived helper over pinned OpenSSH when needed. Existing forwarded sockets still work. The selected user service resolves the program and runs it through the same bounded supervisor as other native commands. It creates no Worker and consumes no Docker or project credentials. No host filesystems, SSH keys, network or Docker socket are added to Core. Terminal grants live in host configuration, independent of the infrastructure journal. A target granted for one interface does not acquire access through the other.

## 10. Performance and reliability

Measure the real product: cold startup, MCP initialize/list/call latency, RSS, idle CPU, native CLI startup/call overhead, indexing duration/freshness, concurrent agents, tunnel deadlines and recovery. Do not use legacy migration scan metrics as product performance evidence.

The shared bounded process runner removes duplicate subprocess-supervision code without adding a runtime dependency, daemon or process.

The workspace registry uses the Python standard-library SQLite driver, indexed uniqueness constraints and short transactions. It avoids an extra service, network hop and third-party persistence dependency. The database is opened per operation with a bounded busy timeout and closed immediately; no long-lived connection pool or background watcher is required.

## 11. Current implementation boundary

The Core, CLI, wheel and standalone Compose runtime ship on `main`. The workspace registry, bounded OpenSpec lifecycle and freshness-gated Codebase Memory Scout integration have native smoke coverage. See the roadmap for verification and remaining production acceptance.

## Simplifying the client workflow

[Workspace orientation and dependency navigation](agent-navigation.md) covers the initial read, module map, native edge directions and evidence boundaries.

Start with `project_list` to identify a saved project and its workspace. Use `workspace_list` for unattached directories. Use `dev_queue` to locate a recent run, then `dev_context` with its ID to continue from recorded state. The handoff suggests inspection for running or closed work, review for a verified change and preview for a reviewed tree. A read never acquires the task, approves a command or publishes code. Use the existing claim operation to recover ownership when appropriate. Keep one MCP catalog across profiles and enforce permissions on every call.

- Core handles MCP sessions and state. Broker alone controls Worker execution. Both use the same release. A separate Docker daemon may need its own copy of the Worker image.
- Git owns source, Beads owns task dependencies and SQLite records attempts. OpenSpec is for significant requirements and decisions. Codebase Memory is a derived index. Superpowers runs in the harness. A small isolated fix can use a short plan and the same verification path.
- Keep remote collaboration in the connected GitHub integration. [GitHub MCP](https://github.com/github/github-mcp-server/blob/main/docs/server-configuration.md) illustrates grouping tools by capability. [Coder](https://coder.com/docs/coder-agents) provisions managed agent workspaces and [Dagger](https://docs.dagger.io/getting-started/introduction/) provides a container execution engine. Neither is required to continue a task from a chat using the existing isolated Worker.
- Prefer reusing an initialized MCP session. On revision `df95eb4a`, three local Compose launches using the tunnel command gave median initialization of 535 ms and `tools/list` of 5.3 ms for 66 tools (44,189 compact JSON bytes). First `lab_status` was 331 ms. In a separate profile, binary hashing took 282 of 326 ms. Eight subsequent calls in one process had a median of 16.8 ms. These measurements exclude the ChatGPT network round trip. Keep full digest checks and the process-local file identity cache. Five paired trials of a three-thread integrity scan increased warm median time from 3.3 to 6.8 ms, so the scan stays serial.

## 12. Development workflow

The implemented CLI records the operator's request and the registered project's committed Git revision. It can verify a patch supplied by the operator or a trusted local executable. It returns a patch with check evidence without a GitHub account.

```mermaid
flowchart TD
    request["User request + local workspace"] --> engine["Development Orchestrator"]
    engine --> route{"Choose workflow by scope"}
    route -->|"Small change"| quick["Short plan"]
    route -->|"Larger or riskier change"| full["Research → design → plan"]
    quick --> build["Implement in an isolated workspace"]
    full --> build
    build --> verify["Tests and a separate review"]
    verify -->|"Rework within limits"| build
    verify -->|"Blocked or retry limit reached"| handoff["Pause for the operator"]
    verify -->|"Verified"| result["Local patch or commit + evidence"]
    result -->|"Local-only + operator approval"| local["Create local Git branch"]
    result -->|"GitHub configured + operator approval"| publish["Push or draft PR"]
```

### Local state and optional providers

- **Work items:** Beads is the native task and dependency authority for local engineering. MCP Lab's SQLite journal stores execution attempts and logs, not a second task backlog. GitHub Issues is an optional external feedback and triage channel, not a second engineering task authority. The existing operator-side `project github PROJECT_ID --section issues` command reads bounded issue metadata through `gh`; the connected GitHub integration can handle external discussions. Neither is required by Core or Workers. Triage selected reports into Beads with their source URL; use the native GitHub PR closing reference where appropriate. No automatic import, bidirectional synchronization, new provider abstraction or webhook service is warranted by the current requirements.
- **Specifications and context:** OpenSpec stores change specifications by workspace identity; Codebase Memory provides verified context for the current Git revision. Small changes can use a short plan and targeted checks.
- **Execution:** local agent adapters and test commands run inside an isolated workspace. The Core owns workspace, tool and privilege boundaries. A local Git worktree is one isolation option. GitHub integration is independent from model choice; fully offline operation also requires local models and available dependencies.
- **Delivery:** the verified local artifact is a complete outcome. A local-only workspace can create a deterministic branch/commit through the fixed Host Execution Broker Git operation; it uses a temporary index and does not change the current worktree or real index. GitHub push, PR and CI are available through a configured integration. Publishing and deployment each have an operator approval gate.

### What to borrow from BMad

- [BMad Method](https://docs.bmad-method.org/) informs the workflow templates: scale planning to the change, clarify requirements before large changes, and use specialist review where it adds evidence.
- [BMad Loop](https://github.com/bmad-code-org/bmad-loop/blob/main/docs/FEATURES.md) informs the execution model: deterministic transitions, bounded attempts, independent verification and operator handoff. MCP Lab owns its state transitions and retains one task authority and one specification system per project.

The implemented local path stores the request and its attempts in owner-only state. Each attempt fetches one recorded commit into a temporary detached checkout. Failed and interrupted attempts retain candidate patches and available logs. A new process can resume a saved candidate within three attempts. A successful check must leave the staged Git tree and its tracked files unchanged. An explicitly selected reviewer runs in a fresh checkout of the verified tree. Its approval is scoped to that tree. The checkouts are removed after the process finishes; the executor, checks and reviewer are trusted local programs.

The local broker publisher requires explicit confirmation, a current attempt lease, a verified and approved tree, a configured project-catalog root and narrowly scoped ACLs on Git metadata. It checks that HEAD still equals the recorded base, applies the patch to a temporary index, rejects candidate paths that overlap dirty, untracked or ignored user data, and creates a deterministic branch with a create-only ref update. It never checks out files or writes the source worktree or index. The optional GitHub adapter requires explicit confirmation, a verified and approved tree, and a destination whose base revision still matches. New GitHub deliveries use one stable branch and commit for the same repository, target branch, base revision and verified tree. A retry or a second matching run reuses the recorded PR. Separate changes can be reviewed and published independently. There is no background PR producer. Automatic route selection and built-in model adapters remain planned.
