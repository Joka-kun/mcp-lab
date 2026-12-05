# MCP Lab — Target Architecture

**Status:** Greenfield foundation in implementation.  
**Decision records:** ADR 0008, ADR 0009, ADR 0010, ADR 0011, ADR 0012 and ADR 0013.

## 1. Objective

Build the smallest self-hosted platform that provides one coherent MCP product surface, manages the mandatory Developer Ecosystem, and adds safe infrastructure capabilities without duplicating upstream systems.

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
                config / policy      native upstreams
                lifecycle / audit   Beads / OpenSpec
                                   Codebase Memory
                                   Superpowers (agent-side)
~~~

This is a logical diagram, not a service decomposition. The default Core is one process. Split a process or container only for a real dependency, state or privilege boundary.

## 3. Product ownership and independence

MCP Lab is its own self-hosted control plane. It must install, configure, diagnose, update, back up and recover itself without a preinstalled Home Lab or another host-management product. Its own project-local configuration and state define the installation; Git defines source history; Beads/OpenSpec/Codebase Memory/Superpowers provide their explicitly assigned native engineering authorities.

MCP Lab owns the minimal workspace registry, profile selection, component lifecycle, policy enforcement, health reporting, audit and recovery orchestration needed by this product. It does not need to recreate an entire general-purpose home-lab manager. Do not call an installed Home Lab AI-dev service, project registry, API, connector or daemon, and do not infer project state from it. Existing installations may be used as ordinary development hosts only when explicitly selected; they are never runtime dependencies or sources of truth. Any migration/import from them is a separate, optional, user-directed operation.

## 4. MCP Core

The first-party server uses the official MCP Python SDK 2.3.0 and starts over stdio. Its actual implementation is the only source of truth for the public MCP tool surface. Do not create a parallel generic tool registry or duplicate JSON Schema implementation.

The initial tool surface is intentionally small and read-only:

- lab_status
- developer_components

The server reports Core readiness separately from full product readiness. A component candidate is not reported as installed or qualified. The exact SDK-backed tests passed GitHub CI on the initial implementation commit: in-process and stdio initialize/tools/list/tool-call.

## 5. Native Developer Ecosystem

- **Beads:** invoke bd with fixed operation mappings and explicit project cwd. Use embedded Dolt for the default single-writer workflow; consider Dolt server mode only after concurrency measurements. Use beads-mcp only when the client cannot run the CLI.
- **OpenSpec:** use the standalone upstream Linux binary and native change lifecycle. Do not install Node solely for OpenSpec when using the official standalone binary.
- **Codebase Memory:** use the upstream portable binary/CLI and native MCP server. The agent-facing MCP channel MUST use --tool-profile=scout; do not expose all or analysis profiles because they include maintenance/trace-ingestion tools. Keep index_repository and other maintenance operations in a separate, explicit one-shot lifecycle path with CBM_ALLOWED_ROOT restricted to the selected workspace. Keep cache/runtime state outside Git and disable watcher, auto_watch and auto_index by default. Codebase Memory 0.12.1 verbose index_status reports live Git context, not the persisted SHA that produced the graph. MCP Lab stores a small atomic receipt (canonical workspace root, indexed Git SHA, clean-tree state, installed CBM version and artifact identity, index mode/time and verified coverage paths) under its own ignored `.state/`. The CLI freshness check rejects graph evidence when the current checkout or installed binary no longer matches. Do not duplicate the graph database. The Core-level proxy that enforces this gate on every agent-facing graph call remains a separate task.
- **Superpowers:** install the upstream plugin/skills in supported agent harnesses. It is not a daemon or an MCP service.

## 6. Bounded adapter contract

Every future CLI adapter must use a fixed executable and operation-to-argv mapping, explicit workspace cwd, environment allowlist, bounded timeout, output cap and cancellation. Caller input must never become a shell command string. Validate paths before process execution and reject symlink/path traversal escapes.

## 7. State ownership

| State | Authority |
|---|---|
| Tasks/dependencies | Beads / Dolt |
| Specs/change artifacts | OpenSpec files + Git |
| Code graph/index | Codebase Memory |
| Agent methodology | Superpowers |
| Source history | Git |
| Remote collaboration | GitHub |
| MCP Lab configuration and lifecycle metadata | Small project-local config/state files |
| Secrets | Supported secret files/references outside Git |

No central database is required for v1.

## 8. Connectivity

The official OpenAI tunnel-client owns tunnel authentication, polling, queueing and response delivery. MCP Lab must not reimplement those protocols. The first target is stdio. Qualify the exact tunnel-client version and ChatGPT connector behavior before selecting multi-channel composition. The tunnel documentation specifies one active stdio-bound client per tunnel ID, a 120-second request deadline and a 10 MiB serialized payload limit; long-running work must be asynchronous or split into bounded job/status/result operations.

Local agents should connect directly over stdio where possible. Remote agents use SSH stdio. Streamable HTTP is deferred until a concrete client requirement exists.

## 9. Infrastructure boundary

Start with read-only diagnostics and SSH to explicitly configured hosts. Docker inventory must use a restricted read-only API boundary or remote Docker context over SSH. Never mount the raw Docker socket into Core. Privileged mutations require named allowlisted operations, separate privilege boundary, explicit confirmation and audit.

## 10. Performance and reliability

Measure the real product: cold startup, MCP initialize/list/call latency, RSS, idle CPU, native CLI startup/call overhead, indexing duration/freshness, concurrent agents, tunnel deadlines and recovery. Do not use legacy migration scan metrics as product performance evidence.

## 11. Current implementation boundary

Implemented: one SDK-backed stdio Core, two read-only status tools, candidate component manifest validation, in-process and stdio integration tests, and an installed project CLI for status, component inventory, candidate installation, bootstrap, Codebase Memory indexing/status and server startup. The managed index path binds the native Codebase Memory graph to an exact clean Git revision, verifies requested path coverage, and atomically records an MCP Lab-owned receipt outside the workspace Git tree. The candidate installer verifies pinned archive size and SHA-256, extracts only one allowlisted regular executable without unpacking archive paths, writes a versioned receipt atomically, and keeps installations under project-local `.state/components/`. It is idempotent and does not activate or qualify candidates. CI partially qualifies Beads 1.3.4, OpenSpec 2.3.0 and Codebase Memory 0.12.1 on Linux amd64 through isolated native workflows; these tests do not yet constitute managed production integrations.

Not yet implemented: Beads ARM64 and remote sync qualification, OpenSpec archive lifecycle, Core-level proxy enforcement for every agent-facing Codebase Memory graph call, incremental reindex/rebuild/recovery, Superpowers installation, signed-checksum verification, native ARM64 qualification, component activation/doctor/update/rollback, Docker packaging, tunnel integration, workspace registry, infrastructure operations and performance baselines.
