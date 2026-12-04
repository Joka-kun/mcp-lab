# MCP Lab — Greenfield Architecture

**Status:** target architecture accepted; implementation in progress  
**Decision:** [ADR 0008](adr/0008-greenfield-platform-and-developer-ecosystem.md)

## 1. Architecture in one view

```mermaid
flowchart TB
  subgraph clients["AI clients"]
    chatgpt["ChatGPT"]
    local["Local coding agents"]
    remote["Other MCP clients"]
  end
  tunnel["Official OpenAI tunnel-client"]
  subgraph core["One canonical MCP Core — modular monolith"]
    protocol["MCP protocol, tool registry and schemas"]
    policy["Authorization, validation, deadlines, errors and audit"]
    developer["Developer capability pack"]
    infra["Infrastructure capability pack"]
    connectors["External connector pack"]
  end
  subgraph upstream["Native Developer Ecosystem"]
    beads["Beads — tasks and dependencies"]
    openspec["OpenSpec — requirements and changes"]
    cbm["Codebase Memory — code graph and index"]
    superpowers["Superpowers — agent skills"]
  end
  subgraph systems["Authorized systems"]
    hosts["Linux hosts / SSH"]
    docker["Docker API through restricted boundary"]
    files["Scoped project files and Git"]
    compute["GPU / local AI compute"]
  end
  chatgpt --> tunnel --> protocol
  local -->|"STDIO"| protocol
  remote -->|"authenticated transport only"| protocol
  protocol --> policy
  policy --> developer
  policy --> infra
  policy --> connectors
  developer --> beads
  developer --> openspec
  developer --> cbm
  developer -.->|"native agent plugin installation"| superpowers
  infra --> hosts
  infra --> docker
  infra --> files
  infra --> compute
```

This is the target boundary, not a claim that every adapter is already implemented.

## 2. Core design

Use a modular monolith: one canonical MCP server process built on the official MCP Python SDK. Capability packs are in-process modules, not separately deployed microservices.

The Core owns protocol lifecycle, one tool registry, typed schemas, per-capability authorization, readiness, bounded execution, structured errors and audit/evidence references. It owns no task/spec/code-graph/skill data and exposes no generic shell.

- ChatGPT: official OpenAI tunnel-client over STDIO.
- Local agents: the same canonical server over STDIO.
- Other clients: Streamable HTTP only after authentication, request limits and transport tests are qualified. No public listener by default.

Use public SDK APIs. Do not bind to private SDK internals or add a second gateway.

## 3. Capability packs

### Developer

The first-class Developer profile installs and manages Beads CLI/Dolt, OpenSpec CLI, Codebase Memory native binary/CLI/graph and the pinned Superpowers agent skill pack. Thin adapters expose native operations through the canonical Core; upstreams retain their native functionality and state ownership.

### Infrastructure

| Capability | Default access |
|---|---|
| Host/hardware inventory and CPU/memory/disk/process/service diagnostics | Read-only, bounded |
| Docker inventory, inspect, stats and logs | Read-only through a restricted API boundary |
| Docker restart/deploy | Disabled until explicit authorization and confirmation |
| SSH and remote host diagnostics | Per-host enrollment, verified host keys and command allowlist |
| Network/VPN/router diagnostics | Read-only; mutations separately authorized |
| Project files | Project-root sandbox, no-follow path handling and bounded operations |
| Git | Repository-scoped operations and explicit write policy |
| GPU/local LLM | Read-only health/resource diagnostics by default |

Never mount an unrestricted Docker socket into the default Core. If Docker Engine API access is required, use a restricted proxy or separately reviewed host-side helper. Do not run Core as root or put it in the host Docker group.

### External connectors

GitHub and other service integrations remain replaceable adapters using native APIs and scoped credentials. No general-purpose connector gateway.

## 4. Data ownership and workflow

| Data | Owner | MCP Lab responsibility |
|---|---|---|
| Tasks, blockers, dependencies, claims and completion | Beads | Install, authorize and require evidence before close |
| Specs, proposals, plans, acceptance and archive | OpenSpec | Install CLI and run validation in CI |
| Code graph, symbols, call graph and index | Codebase Memory | Scope repositories and verify index freshness |
| Engineering skills | Superpowers | Pin and install through each agent's native plugin mechanism |
| Source history | Git | Repository-scoped operations and worktree safety |
| CI results/collaboration | GitHub | Bind evidence to commit and workflow run |

Lifecycle: Beads task → OpenSpec requirements/design → Codebase Memory investigation → Superpowers plan/TDD/review → Git commit → CI → Codebase Memory re-index/receipt → OpenSpec archive → Beads completion.

ROADMAP.md is the product milestone/evidence summary; Beads is the task-level source of truth. No duplicate tracker or spec engine.

## 5. Codebase Memory freshness

A live Git HEAD reported by `index_status` is not, by itself, proof that the published graph was built from that revision.

1. Select a commit SHA and create a clean detached worktree.
2. Run native `index_repository` against that worktree.
3. Confirm SHA and clean state are unchanged.
4. Check `index_status` and `check_index_coverage`.
5. Run representative symbol/source queries with expected results independently verified at that SHA.
6. Persist an evidence receipt with repository identity, worktree, commit SHA, CBM version, index result and query evidence.

Graph queries are stale or refused if the current source snapshot does not match the receipt. The receipt is metadata, not a second index.

## 6. Concurrency

Do not build an agent orchestrator. Agents claim independent Beads tasks and use Git worktrees. Embedded Beads Dolt is the single-writer default. Test concurrent writes; switch to server mode only if measured parallelism requires it, then qualify backup/restore/rollback. Give each worktree an explicit Codebase Memory revision receipt.

## 7. Security

- Non-root Core; read-only root filesystem where practical.
- No unrestricted shell, arbitrary command strings or root escalation.
- Allowlisted executables and argv arrays, fixed working directories, deadlines, output caps and sanitized environments.
- Per-capability authorization; read-only by default.
- Explicit confirmation for destructive or externally visible mutations.
- Project-root filesystem sandbox; reject traversal and symlink escapes.
- SSH host-key verification and per-host identities.
- Dedicated secret files/provider references; never log secret values.
- Restricted Docker boundary; no raw socket in Core.
- Audit actor, capability, argument summary, outcome and evidence.

## 8. Configuration, state and lifecycle

One product configuration and CLI manage profiles, component versions, readiness and recovery.

- Config: validated, versioned and secret-free.
- Secrets: separate owner-controlled files or secret-provider references.
- Beads: native Dolt state; never edit database files directly.
- OpenSpec: versioned Markdown.
- Codebase Memory: native rebuildable graph/index.
- Superpowers: pinned upstream skills and agent-native installation.
- Evidence: small receipts linking commit, tests, CI, spec and index; no mirrored task/spec content.

The Developer profile independently installs, diagnoses, pins, updates, backs up, restores and rolls back each component. Keep its dependencies out of the minimal Core image unless selected.

## 9. Build versus adopt

| Area | Decision | Reason |
|---|---|---|
| MCP protocol | Adopt official SDK | No custom protocol |
| ChatGPT transport | Adopt official tunnel-client | Supported direct integration |
| Tasks/specs/code intelligence/skills | Adopt Beads/OpenSpec/Codebase Memory/Superpowers | Native domain ownership |
| Host access | Thin scoped OpenSSH/native adapters | No generic shell |
| Docker | Engine API/Compose behind restricted boundary | No unrestricted socket |
| MCP Core | Build small modular monolith | Owns policy and integration, not domain state |
| Gateway/queue/database | Reject for v1 | No measured need |

## 10. Legacy boundary

The prior migration branch, 38 registrar inventory, historical 41/42-tool catalogue, runtime snapshots and candidate staging pipeline are not product requirements. Preserve evidence while checking imports, build inputs, tests, docs and rollback references before deletion. Reuse only independently verified deployment, secret-handling, tunnel-client, checksum and CI mechanisms. No production service or tunnel is changed.
