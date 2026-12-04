# MCP Lab — Greenfield Product Architecture

**Status:** target architecture selected; implementation and end-to-end qualification in progress.

## 1. Product boundary

MCP Lab is one self-hosted product with two equal domains:

1. AI Infrastructure — Linux computers and servers, Docker, network/SSH, storage, files, hardware, local AI compute and controlled operations.
2. AI Developer Platform — tasks, specifications, codebase intelligence, agent skills, Git/GitHub, testing, engineering workflows and multi-agent coordination.

The platform provides a common installation, configuration, authorization, diagnostics, update, backup and recovery model. It does not absorb the internal implementation of upstream products.

## Replacement independence

MCP Lab is the complete replacement product, not an extension, wrapper or control-plane client for the previously installed system.

- It must install, start, operate, update, diagnose, back up and restore without the legacy Home Lab/Hermes runtime being present or reachable.
- It must not import or depend on legacy configuration, service registries, project inventories, databases, secrets, credentials, filesystem paths, host identities, tunnel IDs or deployment state.
- The legacy installation and its historical inventories are not architecture, capability, compatibility or acceptance authorities. A legacy capability list may be treated only as an untrusted discovery hint; each capability must be re-derived from current product requirements and specified in MCP Lab's own OpenSpec.
- MCP Lab owns its own product configuration, state, secrets, component lifecycle, tunnel-client instance, health/diagnostics and recovery process.
- Remote Linux hosts, routers, Docker engines and Git repositories are external targets selected and configured by the operator. They are not bootstrap services or sources of product truth.
- Globally installed host copies of Beads, OpenSpec or Codebase Memory do not count as installed MCP Lab components. The MCP Lab Developer profile must provision and verify its own pinned components.
- Clean-room acceptance starts on a supported host with Docker/Compose and operator-supplied credentials only. It must not assume a prior MCP system, registry, tunnel or host-specific configuration.

No legacy tool count or registrar parity target is imposed. Product capability acceptance is defined by the active MCP Lab requirements, security contracts and end-to-end tests.

## 2. Selected architecture

Use a **modular monolith** with one canonical MCP Core, one operator CLI and separately replaceable upstream executables. Use Docker Compose as the initial deployment/lifecycle boundary.

~~~text
Host OS
  Docker Engine + Compose
  bin/mcp-lab
       |
       +---- Core profile
       |       MCP Core (one process)
       |       official tunnel-client (stdio child)
       |       project-local state + secrets
       |
       +---- Developer profile
       |       isolated Developer OCI image
       |       bd (Beads)
       |       openspec
       |       codebase-memory-mcp
       |       Superpowers native agent-plugin instructions
       |
       +---- Infrastructure profile
               same MCP Core
               optional narrow host helper
               explicit host/Docker/SSH capability grants

AI clients
  ChatGPT -- official OpenAI tunnel-client -- stdio -- MCP Core
  Local agent -------------------------------- stdio -- MCP Core
  Remote local agent ---------------------- SSH stdio -- MCP Core
  Other compatible clients --------------- supported MCP transport
~~~

The Core is not an MCP gateway. It is the product's canonical server and owns its own tools. Native upstream CLIs are invoked through thin, fixed-argument adapters. Codebase Memory may also be connected directly as an MCP server by clients that explicitly choose that topology; MCP Lab does not need to proxy every upstream MCP tool to remain integrated.

## 3. Core responsibilities

MCP Core owns only product-specific behavior:

- MCP protocol lifecycle, tool registration, validation and structured results.
- Product configuration, profile/capability readiness and health.
- Authorization and audit policy.
- Safe, bounded invocation of native upstream CLIs.
- Scoped filesystem and Git operations.
- Narrow infrastructure capability interfaces.
- Component lifecycle and compatibility reporting.

The current Core uses the official MCP Python SDK 2.3.0, which supports the 2026-07-28 protocol revision and earlier clients. The runtime image currently pins official OpenAI tunnel-client 0.0.20; 0.0.22 remains a candidate until isolated upgrade, doctor, STDIO and rollback acceptance passes. These are MCP Lab-owned pins, not inherited versions or configuration from another installation. Release availability alone is not qualification.

Use STDIO by default. Streamable HTTP is supported only where there is an actual client requirement; bind to loopback by default and enforce Host/Origin checks and authentication before any non-loopback exposure. Do not implement legacy SSE as a new transport.

## 4. Developer Ecosystem ownership

| Upstream | Sole owner | MCP Lab adapter responsibility |
|---|---|---|
| Beads | Task records, dependency graph, readiness and task lifecycle | Invoke native bd commands; validate project root; expose bounded JSON operations |
| OpenSpec | Specs, change proposals, validation and archive | Invoke native openspec commands; keep project-local change artifacts |
| Codebase Memory | Index, parser, symbol graph, relationships and impact analysis | Invoke native CLI/MCP surface; confine roots; record and verify Git revision freshness |
| Superpowers | Skills, engineering methodology and agent workflow | Pin version and guide native agent-plugin installation/discovery; no daemon |

No duplicate task database, specification engine, code intelligence graph or agent methodology.

### Index freshness contract

Index only a clean, committed Git worktree for the initial product workflow:

1. Record the repository HEAD SHA.
2. Confirm the worktree is clean.
3. Run the native Codebase Memory indexing command.
4. Check index status and coverage using native upstream tools.
5. Re-read Git HEAD and worktree status.
6. Publish the index as fresh only if the HEAD is unchanged, the worktree remains clean and coverage checks pass.

If the source changes during indexing, the result is stale and must not be reported as current. MCP Lab stores the revision receipt; it does not implement a second indexer.

### Engineering lifecycle

~~~text
Beads task + dependencies
       |
       v
OpenSpec proposal/specification/acceptance
       |
       v
Codebase Memory investigation at exact Git revision
       |
       v
Superpowers planning, TDD, implementation and review
       |
       v
Git commit + CI tests/security checks
       |
       v
MCP Lab acceptance evidence
       |
       v
OpenSpec archive + Beads completion
       |
       v
Codebase Memory reindex at the new clean commit
~~~

The integration must refuse its supported task-completion workflow when required test, commit, specification or index evidence is absent. Native tools remain authoritative; MCP Lab does not claim it can prevent an operator from bypassing the workflow by directly invoking an upstream CLI outside MCP Lab.

For concurrent agents, prefer separate Git worktrees and native Beads claims. Do not introduce a custom scheduler or message broker. Add additional locking only when concurrency tests demonstrate a real race that upstream tools do not already handle.

## 5. Infrastructure capabilities and trust boundaries

### Default Core

- Read-only host and project diagnostics where the information is available without privileged host access.
- Scoped project discovery, search, read and Git inspection.
- Bounded connectivity checks.
- Read-only Docker inspection only through an explicitly scoped interface.
- Capability readiness and authorization explanations.

### Optional host helper

Host-level process/service inspection, Docker administration, router/network changes and privileged operations must not run inside the Core container with broad host privileges.

If a capability requires host access, use a small separate helper with named operations, per-capability authorization, fixed argument schemas, timeouts, output limits and audit records. It runs with the minimum OS privileges needed for that operation. Do not expose a generic shell or unrestricted Docker API. If the narrow helper cannot safely implement an operation, the capability remains disabled.

### Filesystem and process controls

- Resolve every project path under an operator-approved root.
- Reject traversal and symlink escapes; use descriptor-relative operations where available.
- Invoke subprocesses with argument arrays, never shell interpolation.
- Allowlist executable paths and commands.
- Use a minimal environment allowlist; never inherit secrets accidentally.
- Bound process time, stdout/stderr and concurrent invocations.
- Separate read-only and mutating tools.
- Require explicit confirmation for destructive or externally visible actions.
- Keep secrets out of Git, logs, process arguments and image layers.

## 6. State and deployment

One installation lives in one project directory.

- .state/: configuration, logs, local indexes and mutable product state.
- .secrets/: operator API keys and server-specific credentials, restrictive permissions.
- .beads/: Beads' native project task database.
- openspec/: OpenSpec specifications, active changes and archived changes.
- Git: authoritative source history and tracked project artifacts.

The Developer profile installs Beads, OpenSpec and Codebase Memory into a **dedicated Developer OCI image**. The Developer image extends the exact Core runtime and contains only the pinned native artifacts plus their inspectable lock manifest and third-party notices. It does not add those binaries or their dependencies to the Core image.

The Developer Compose service is opt-in. It runs non-root with a read-only container filesystem, no Docker socket, no tunnel API key and no server secrets. Its write access is limited to the selected project workspace and its project-local state. The project secrets directory is masked inside the container.

Superpowers is installed through each supported agent's native plugin/skills mechanism, not copied into a background service or the Developer image. MCP Lab records its exact upstream pin and provides native install/update/discovery instructions.

No database or broker is added to MCP Lab Core. Beads owns its embedded Dolt store; OpenSpec owns its plain project files; Codebase Memory owns its index/cache; Git owns source history.

## 7. Installation and component lifecycle

Target commands:

- install --profile core|developer|infrastructure|full
- config show|validate
- doctor
- components list|status|update|rollback
- developer status|init|verify
- backup and restore

Each upstream component has its own exact version, artifact hash or commit pin, compatibility record, install/update procedure, health check, backup/recovery behavior and rollback plan. An upstream update must not force unrelated components to update.

The Developer profile must install and support all four mandatory projects. A successful download or version command is not end-to-end qualification.

## 8. Alternatives considered

| Architecture | Benefits | Costs / reason |
|---|---|---|
| One MCP Core + native upstream CLIs | Small runtime, direct ownership, low duplication, one product install | Requires thin adapters and a good lifecycle contract |
| MCP gateway aggregating several MCP servers | Convenient federation and central routing | Adds a second registry/session/auth layer; duplicates the official tunnel binding for the current single-server product |
| Four independent MCP servers configured separately | Maximum component independence | Splits install, credentials, policy, health and client setup; does not provide the required unified product experience |

Select the first option. Preserve the ability to connect Codebase Memory directly for clients that prefer its native MCP server. Revisit an established gateway or isolated MCP runtime only when a measured multi-server/federation/security requirement justifies it.

## 9. Performance policy

- Keep Core free of indexing engines, task databases, message brokers and agent skill daemons.
- Install Developer binaries only in the Developer profile.
- Disable Codebase Memory's watcher and optional UI by default; index on demand.
- Avoid duplicate source reads and redundant Git scans.
- Measure startup, RSS, CPU, MCP latency, indexing time, image size and concurrent operations.
- Report performance changes only with repeatable before/after benchmarks.

## 10. Acceptance evidence

- Clean Linux install on supported architecture.
- Reproducible, checksum-verified artifacts and pinned builds.
- MCP protocol tests for STDIO and Streamable HTTP where enabled.
- ChatGPT tunnel and local STDIO client connectivity.
- Real Beads create/dependency/ready/claim/close workflow.
- Real OpenSpec propose/validate/apply/archive workflow.
- Real Codebase Memory index/query/coverage/revision-freshness workflow.
- Superpowers skill discovery and supported agent use in each supported harness.
- One end-to-end MCP Lab change using all four projects.
- Negative authorization, path traversal, symlink, timeout, output-limit and secret-isolation tests.
- Infrastructure read-only and separately authorized mutating-operation tests.
- Component update, backup, restore and rollback tests.
- CI, dependency and provenance scans.
- Performance baselines and multi-agent concurrency tests where supported.

No component is marked complete until its end-to-end evidence exists.
