# Design

## Context

See `proposal.md` for motivation and `specs/infrastructure-control/spec.md` for the external contract. Current MCP Lab has one Core, a shared bounded subprocess runner, and owner-only SQLite state; it has no infrastructure target registry, operation authorization model or audit journal. The live Beads database and shell/Compose access to the deployment host are unavailable in this checkout, so its current task state and deployment digest cannot be treated as verified.

## Goals / Non-Goals

**Goals:**
- One typed operation path for local and remote infrastructure targets.
- Docker as the first complete, independently testable adapter.
- Preserve a single MCP Core, primary Compose deployment, and SQLite state store.
- Make remote execution and rootful Docker privilege boundaries explicit.

**Non-Goals:**
- General shell, arbitrary Docker Engine API proxying, network discovery, or an unrestricted socket mount.
- A persistent executor daemon, second database, separate admin application, or additional deployment profile.
- Automatic access to deployment host production services, Home Lab, or unregistered machines.

## Decisions

### One operation pipeline and explicit target registry

Add an internal provider contract that resolves an operator-created target ID, validates a typed operation request, evaluates policy, acquires a per-target/resource lease, executes through a provider adapter, and persists the outcome. MCP and CLI entry points call the same service; they do not have independent command registries. The stable operation ID determines a fixed argument builder. There is no API accepting a command string.

The MCP surface exposes target registration/listing and operation planning/execution through the canonical Core. Registration never scans the network. A target records provider, canonical endpoint/host identity, non-secret connection references and supported capabilities; credentials live in owner-only files under project state and are never copied to SQLite, logs or tool results.

### Local and remote executors

Local adapters use the shared bounded process runner and fixed executables. Remote Linux hosts use OpenSSH with strict host-key checking, a per-target identity and a versioned MCP Lab executor installed as a forced command for its dedicated key. The Core sends a bounded typed JSON request over stdin; the host helper validates protocol version, operation ID and typed arguments, then selects fixed executables/argv. It rejects PTY, forwarding and any other command. The helper is an ordinary bundled executable, not a resident service.

Do not use a Docker SSH context as the authorization boundary: it forwards the Docker API, so the remote account's Docker permission determines the actual authority. Do not mount the raw Docker socket in Core. A rootless Docker target is preferred. A rootful Docker target is labeled host-administrator-equivalent; no wrapper claims to sandbox a compromised executor from the authority of its daemon account. Docker authorization plugins are not the first boundary because their HTTP coverage and streamed/hijacked operations make a complete policy difficult, and they add daemon configuration and lifecycle.

### One SQLite journal with leases and action-bound plans

Extend the existing SQLite schema with target metadata, expiring operation plans, idempotency keys, per-target/resource leases and append-only operation events. Store no secret bytes. A plan binds target ID, operation ID, normalized argument digest, risk, expiry and recovery metadata. Destructive execution consumes a one-time confirmation bound to that exact plan. Critical actions require a visible impact plan and a concrete recovery path. Persist intent before side effects; after restart, reconcile observable state and never automatically replay an ambiguous destructive request. If audit persistence fails, state-changing operations fail closed.

The policy decision is evaluated in the operation service for every call and every remote target. SQLite records execution state and evidence; it does not by itself authorize an action. Target permissions and accepted privilege level are explicit, owner-only MCP Lab configuration and are validated at startup.

### Phased adapters

First complete Docker inventory, inspect, bounded logs/stats and named container/image/network/volume lifecycle operations, with fake-engine unit tests and integration tests against an isolated Docker Engine. Next implement Compose only for registered canonical project roots, with effective-config preview, policy validation, health verification and rollback. Then add Linux service/process/log operations and network diagnostics; network mutations remain a later capability with a proven rollback path. Each adapter reuses the same target, policy, lease, confirmation and audit services.

Compose runs the canonical MCP Lab image only. It gains the minimum packaged OpenSSH client and pinned Docker CLI needed for configured remote targets; it has no Docker socket mount and no second deployment profile. Remote connectivity is used only for explicitly registered targets. Local-only development stays functional with no remote target and without GitHub or Home Lab.

### Qualification and rollout

Before live deployment, qualify on a disposable Docker Engine and SSH host: allow/deny cases, target isolation, host-key mismatch, command-injection attempts, output/deadline limits, cancellation, concurrent leases, idempotent retry, crash recovery, Docker lifecycle and Compose rollback. Run full unit/integration suites, strict OpenSpec validation, CI, Secret Scan and independent security review. Only then run a separately scoped deployment host smoke test against disposable resources; do not touch the router, production containers, active Compose projects or services without separate permission.

## Risks / Trade-offs

- **A forced-command helper still carries the authority of its operating-system account** → use rootless Docker where practical, fixed operations, a dedicated account/key, no forwarding/PTY, and visible host-admin risk for rootful engines.
- **A JSON protocol parser can become an injection boundary** → version and strictly validate a small schema, reject unknown fields, use structured argv and test hostile encodings and values.
- **SQLite cannot atomically commit with a remote side effect** → persist intent/lease first and reconcile target state after interruption; never promise exactly-once behavior for non-idempotent operations.
- **Compose files can mount or control host resources** → restrict to registered roots, inspect the fully rendered configuration, classify privilege/host-path requests as critical, and require explicit policy plus rollback.
- **Bundled Docker/OpenSSH increases image size and update surface** → pin exact artifacts/package versions, include only client binaries, measure final image and refresh on a documented cadence.
- **Current environment lacks deployment host shell/Compose and live Beads access** → do not claim remote deployment or task-state verification; keep these as explicit acceptance evidence still required.

## Migration Plan

1. Add backward-compatible SQLite migrations; existing workspace, component and workflow tables remain intact.
2. Leave infrastructure targets empty by default. Existing configurations do not acquire new host permissions on upgrade.
3. Bundle the executor and clients without enabling any host access until an operator registers a target and provisions its restricted key/host key.
4. Roll back by disabling infrastructure targets and reverting to the previous image; preserve SQLite state and provide a schema-compatible backup restore path.

## Open Questions

None that change the initial architecture. The exact deployment host host account, rootless Docker availability, target credentials and disposable Engine location are deployment facts to discover during qualification; they do not authorize production changes.
