# MCP Lab — Target Architecture

**Status:** Greenfield foundation in implementation.  
**Decision records:** ADR 0008, ADR 0009, ADR 0010, ADR 0011 and ADR 0012.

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

## 3. MCP Core

The first-party server uses the official MCP Python SDK 2.3.0 and starts over stdio. Its actual implementation is the only source of truth for the public MCP tool surface. Do not create a parallel generic tool registry or duplicate JSON Schema implementation.

The initial tool surface is intentionally small and read-only:

- lab_status
- developer_components

The server reports Core readiness separately from full product readiness. A component candidate is not reported as installed or qualified. The exact SDK-backed tests passed GitHub CI on the initial implementation commit: in-process and stdio initialize/tools/list/tool-call.

## 4. Native Developer Ecosystem

- **Beads:** invoke bd with fixed operation mappings and explicit project cwd. Use embedded Dolt for the default single-writer workflow; consider Dolt server mode only after concurrency measurements. Use beads-mcp only when the client cannot run the CLI.
- **OpenSpec:** use the standalone upstream Linux binary and native change lifecycle. Do not install Node solely for OpenSpec when using the official standalone binary.
- **Codebase Memory:** use the upstream portable binary/CLI and native MCP server. The agent-facing MCP channel MUST use --tool-profile=scout; do not expose all or analysis profiles because they include maintenance/trace-ingestion tools. Keep index_repository and other maintenance operations in a separate, explicit one-shot lifecycle path with CBM_ALLOWED_ROOT restricted to the selected workspace. Keep cache/runtime state outside Git and disable watcher, auto_watch and auto_index by default. Codebase Memory 0.12.1 verbose index_status reports live Git context, not the persisted SHA that produced the graph. MCP Lab must store a small atomic index receipt (canonical root, indexed Git SHA, clean-tree state, CBM version and index time) and reject graph-based evidence when the current checkout no longer matches it. Do not duplicate the graph database.
- **Superpowers:** install the upstream plugin/skills in supported agent harnesses. It is not a daemon or an MCP service.

## 5. Bounded adapter contract

Every future CLI adapter must use a fixed executable and operation-to-argv mapping, explicit workspace cwd, environment allowlist, bounded timeout, output cap and cancellation. Caller input must never become a shell command string. Validate paths before process execution and reject symlink/path traversal escapes.

## 6. State ownership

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

## 7. Connectivity

The official OpenAI tunnel-client owns tunnel authentication, polling, queueing and response delivery. MCP Lab must not reimplement those protocols. The first target is stdio. Qualify the exact tunnel-client version and ChatGPT connector behavior before selecting multi-channel composition. The tunnel documentation specifies one active stdio-bound client per tunnel ID, a 120-second request deadline and a 10 MiB serialized payload limit; long-running work must be asynchronous or split into bounded job/status/result operations.

Local agents should connect directly over stdio where possible. Remote agents use SSH stdio. Streamable HTTP is deferred until a concrete client requirement exists.

## 8. Infrastructure boundary

Start with read-only diagnostics and SSH to explicitly configured hosts. Docker inventory must use a restricted read-only API boundary or remote Docker context over SSH. Never mount the raw Docker socket into Core. Privileged mutations require named allowlisted operations, separate privilege boundary, explicit confirmation and audit.

## 9. Performance and reliability

Measure the real product: cold startup, MCP initialize/list/call latency, RSS, idle CPU, native CLI startup/call overhead, indexing duration/freshness, concurrent agents, tunnel deadlines and recovery. Do not use legacy migration scan metrics as product performance evidence.

## 10. Current implementation boundary

Implemented: one SDK-backed stdio Core, two read-only status tools, candidate component manifest validation, in-process and stdio integration tests. CI partially qualifies Beads 1.3.4, OpenSpec 2.3.0 and Codebase Memory 0.12.1 on Linux amd64 through isolated native workflows; these tests do not yet constitute managed production integrations.

Not yet implemented: canonical Beads workspace, OpenSpec archive lifecycle, MCP Lab-owned Codebase Memory index receipt/stale-evidence gate and rebuild lifecycle, Superpowers installation, component installation/updates, Docker packaging, tunnel integration, workspace tools, infrastructure operations and performance baselines.
