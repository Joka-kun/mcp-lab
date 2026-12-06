# Host Execution Broker — security and performance

This document records the secure execution loop added on the PR #177 branch:
a separate **Host Execution Broker** between the hardened MCP Lab Core and
isolated **Docker Workers**, reached over a local Unix Domain Socket. It is
the security and performance report for that change; work status stays in
`ROADMAP.md` and requirements in the OpenSpec specs.

## Architecture

Three levels, one responsibility each:

- **MCP Lab Core** (hardened container): MCP tools, orchestrator, Beads
  ownership/attempt fencing, SQLite run state, policy, audit, queues. It never
  holds the Docker socket, never gets arbitrary host filesystem access, and
  never runs an arbitrary shell command. For a Docker-backed worker it stages
  the run's work area under the shared execution root and asks the broker.
- **Host Execution Broker** (separate non-root service, `mcp_lab.broker`): a
  Unix Domain Socket server with a minimal typed API (`worker.start`,
  `worker.status`, `worker.cancel`, `worker.result`, `health`). It authorizes
  every request, launches and supervises one container per task through a
  fixed argv template, enforces limits, audits every operation, cancels, and
  recovers after a crash. It is scoped to the execution root.
- **Docker Workers** (per-task containers): the isolated execution, with the
  qualified hardening in `mcp_lab.docker_worker` (no network, read-only root,
  dropped capabilities, non-root user, resource limits, disposable work area).

The Core's Docker path (`orchestrator._launch`) delegates to the broker client
when `MCP_LAB_BROKER_SOCKET` is set; `docker_worker` is the broker's execution
backend, not a parallel launcher. The bounded local (non-Docker) check path is
a separate, already-bounded mechanism inside the Core and is unchanged.

## Security model

Threats and the controls that answer them:

- **Compromised or malicious Core client.** The broker does not trust the
  client. Every request is authorized: the operation must be allowed, the
  workspace must resolve through `resolve_workspace` (a registered workspace,
  never an arbitrary path), the worker image must be on the configured
  allowlist, argv must be a list of strings without NUL, every path must be
  confined to the execution root, and limits must be inside configured bounds.
  Refusals are typed and audited.
- **OS-level client identity.** The socket is created owner-only (`0600`), so
  access is gated before any request is read. `SO_PEERCRED` identifies the
  connecting process (uid/pid); the broker records it on every audit row and
  can refuse identities outside a configured allowlist.
- **Path traversal and symlink escape.** Every named path is resolved and must
  stay inside the execution root; symlinks are resolved, so a link pointing out
  of the root is refused, and `..` traversal is normalized away. Tested for a
  checkout outside the root, a traversal path, and an escaping symlink.
- **Command injection.** Execution is argv-only (no shell). The broker's only
  host-side execution surface is the fixed `docker` argv template assembled from
  validated parts; check commands run inside the isolated container, where the
  container is the security boundary.
- **Resource exhaustion.** Per-worker memory, CPU, process-count and timeout
  limits and output caps, on top of the existing admission control.
- **Leaked or orphaned containers.** Workers run with `--rm`; the broker removes
  the container on the failure and cancel paths, and reconciles persisted
  in-flight intents on startup (removing orphaned containers and marking them
  interrupted) without replaying destructive work.
- **Stale or transferred ownership recording a result.** The broker never
  writes ownership or attempt state; that stays with the Core's attempt-token
  fencing. Cancellation surfaces the attempt as interrupted rather than
  recording a result.
- **Audit evasion.** Every operation writes an audit row (timestamp, peer
  identity, operation, request digest, workspace, image, outcome, duration).
  State-changing operations are fail-closed on the audit store.
- **Idempotency.** `worker.start` is keyed by an idempotency key; the
  check-record-register sequence is atomic under the service lock, so two
  concurrent starts sharing a key can never both launch.

## Rootless finding and the minimal-privilege decision

Rootless Docker was qualified first, per the mission. On the verification host
(Ubuntu 24.04, docker-ce 29.9.3, rootlesskit 1.1.1): unprivileged user
namespaces are enabled, `subuid`/`subgid` ranges exist for the user, the user
slice already delegates the `cpu`/`memory`/`pids` cgroup controllers, and a
rootless `dockerd` can be started under rootlesskit (the daemon initializes and
can pull images). However, launching it manually runs into host-owned runtime
paths at each layer — `/etc/hosts` permissions (restored to the standard 644),
traversal of `/run/docker` for the plugins directory, and the containerd shim
socket under `/run/containerd` — because docker-ce does not ship the
`dockerd-rootless-setuptool.sh`/systemd user service that configures those
automatically. Rootless is achievable in principle but needs a systematic host
runtime setup that is out of scope to force here, and touching the shared
`/run/docker` risks the running rootful daemon. The disposable rootless
instance was removed and the host restored.

Per the mission's fallback, the adopted model is the **minimal-privilege
alternative**: rootful Docker with the broker running as a non-root user that
needs only Docker-socket access; the broker's host-side execution surface is a
fixed argv template; containers carry the hardened flags above and no
privileged container is ever created. The residual risk is that Docker-group
access is host-root-equivalent; it is mitigated by the broker's narrow
fixed-argv surface, per-request authorization, path confinement, audit, and the
absence of privileged containers. Rootless Docker (or daemon `userns-remap`) is
the documented path to remove that equivalence once the host runtime setup is
done deliberately.

## Performance

The broker adds one bounded Unix Domain Socket round-trip per worker on top of
the existing Docker CLI invocation; container startup (image layer setup, the
disposable checkout copy, the check itself) dominates the worker lifetime, so
the relative overhead of the IPC hop and the authorization/audit work is small.
The broker is threaded (one connection per client, a thread per in-flight
worker), so concurrent workers do not serialize on the control channel. The
audit and intent writes are SQLite in WAL mode behind a short lock.

A load/before-after CPU/RAM/time benchmark against the direct-launch baseline
is recorded as future work; the qualification below exercises correctness and
isolation rather than throughput.

## Qualification evidence (2026-12-06)

- Unit/integration: 17 broker tests (schema validation, layered authorization
  refusals, path confinement incl. traversal and symlink escape, idempotent
  duplicate starts, cancellation, crash recovery, audit, a real-socket
  server/client round-trip, owner-only socket mode, malformed-request
  handling) plus an orchestrator→broker integration test. Full suite: 507
  passed + 2 skipped + 101 subtests locally; 509 passed + 101 subtests on the
  mini-PC with the native Beads integration test executing.
- The production Compose topology is asserted to mount no Docker socket into
  the Core (`CoreHasNoDockerSocketTests`).
- Real-container qualification on the mini-PC with the pinned worker image:
  a worker ran end to end through the broker and returned a bounded result
  (`1234+5678` → `6912`); a network probe inside a worker failed (no network,
  exit 1); the audit trail recorded the operations; and cancelling a live
  worker terminated it (`state: cancelled`). `ALL_QUALIFICATION_CHECKS_PASSED`.

## Remaining work

- Load/before-after CPU/RAM/time benchmark vs the direct-launch baseline.
- Connecting the production Compose topology to the broker (a shared
  execution-root volume and the broker service) — prepared, not connected,
  until qualification and an operator deployment decision.
- Rootless Docker (or `userns-remap`) as the path to remove the Docker-group
  equivalence, once the host runtime setup is done deliberately.