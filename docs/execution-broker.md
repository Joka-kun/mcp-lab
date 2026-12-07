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

## Rootless Docker re-qualification (2026-12-07) and the execution-model decision

Rootless Docker was re-qualified on the verification host (Ubuntu 24.04,
docker-ce 29.10.1) with the official tooling. The earlier manual rootlesskit
experiment (which ran into host-owned `/run/*` paths) was not treated as proof
of impossibility; the official `docker-ce-rootless-extras` package and
`dockerd-rootless-setuptool.sh` were used instead.

Infrastructure qualification — all PASS:

- `docker-ce-rootless-extras` installed; `dockerd-rootless-setuptool.sh`
  present.
- Prerequisites: unprivileged user namespaces enabled; `subuid`/`subgid`
  `core:100000:65536`; cgroup v2 with the user slice delegating
  `cpu memory pids`; AppArmor present on the platform.
- `dockerd-rootless-setuptool.sh install --force` created and started the
  rootless `docker.service` systemd user service (enabled), with linger on.
- User Docker socket `/run/user/1000/docker.sock` (owner/group access).
- Auto-start and recovery: the user service is enabled and, after
  `systemctl --user restart docker`, the socket returns and containers run.
- Network isolation: a `--network=none` worker cannot reach the network.
- CPU/memory/PID limits applied and enforced (HostConfig Memory, NanoCpus,
  PidsLimit; ReadonlyRootfs; CapEff all-zero; non-root uid).

Host protection: the setuptool switches the default Docker CLI context to
`rootless`. On a host that also runs the rootful live deployment and tunnel,
that would point the tunnel's `docker compose exec` at the rootless daemon
(which does not carry the live project). The default context was restored to
`default` (rootful) immediately after setup; the rootless daemon keeps running
and is reached only through an explicit endpoint. Rootless was staged
additively and the existing rootful infrastructure was left untouched.

Rootless worker execution — a real integration gap was found (not a fundamental
blocker): a broker-launched worker container run with
`--user <host_uid>:<host_gid>` cannot read the host-user-owned (0700/0600)
execution-root files under rootless, because the container uid maps to a subuid
rather than the host user. A focused diagnosis confirmed the cause and the fix
direction: a rootless container running as the namespace root (which maps to
the host user and is still non-root on the host) reads those files, while
`--user 1000:1000` does not.


The fix has been implemented and unit-tested (2026-12-07), and refined by a
real rootless-daemon container qualification: the broker runs a one-time
structured probe (`docker info --format '{{json .SecurityOptions}}`, bounded
output, never text-scraped) at startup and selects the container user per
mode. The qualification showed the worker image pins a non-root default USER
(65532), which under a rootless daemon maps to a subuid that cannot read the
host user's execution areas; rootless workers therefore run as namespace root
(`--user 0:0`), where uid 0 maps to the host user and stays non-root on the
host. Rootful workers keep the explicit non-root host user. An undetectable
daemon degrades to the rootful default. Container hardening is unchanged in
both modes (read-only root, `--cap-drop=ALL`, `no-new-privileges`,
`--network=none`, PID/memory/CPU limits).

Execution-model decision: rootful Docker remains the qualified production
execution path (broker qualification passed on rootful: bounded result,
no-network isolation, audit trail, cancellation of a live worker). Rootless is
fully qualified at the infrastructure level; its worker uid integration is
implemented, unit-tested and qualified against a real rootless daemon
(2026-12-07). Production is not switched to rootless until an operator makes
the deployment decision. The residual risk of the rootful path
(Docker-group access is host-root-equivalent) is mitigated by the broker's
narrow fixed-argv surface, per-request authorization, path confinement, audit,
and the absence of privileged containers; rootless (or daemon `userns-remap`)
is the documented path to remove that equivalence.

## Performance

The broker adds one bounded Unix Domain Socket round-trip per worker on top of
the existing Docker CLI invocation; container startup (image layer setup, the
disposable checkout copy, the check itself) dominates the worker lifetime, so
the relative overhead of the IPC hop and the authorization/audit work is small.
The broker is threaded (one connection per client, a thread per in-flight
worker), so concurrent workers do not serialize on the control channel. The
audit and intent writes are SQLite in WAL mode behind a short lock.

Load and before/after overhead were measured on 2026-12-07 against the local
rootful daemon (8 concurrent workers, each a 3-second check under a 128 MiB /
1 CPU budget): 8/8 workers done in 6.09 s wall (1.31 runs/s) with uniform
per-worker latency (p50 6.07 s, p95 6.08 s — no control-channel serialization),
health responsive during the run and one audit row per start. The same worker
through the broker versus a direct launch measured a median delta of +0.01 s
(3.77 s vs 3.76 s): container startup dominates the worker lifetime, so the
authorization, audit and IPC layer costs roughly 10 ms per worker.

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
- 2026-12-07 real-container re-qualification on both daemon modes with the
  worker image: rootful (coordinator host) and rootless (mini-PC user daemon)
  each passed 13/13 checks — bounded result, mode-aware container user
  (rootful: explicit host uid; rootless: `--user 0:0`, namespace root mapping
  to the host user), host-user-owned execution root readable under rootless,
  empty capability set, memory limit enforced, network isolated, idempotent
  duplicate start, live cancellation with container removal, audit trail and
  allowlist refusal.

## Remaining work

- Connecting the production Compose topology to the broker (a shared
  execution-root volume and the broker service) — prepared, not connected,
  until an operator deployment decision.
- Rootless worker integration is implemented, unit-tested and qualified
  against a real rootless daemon (2026-12-07). Switching production to
  rootless — which removes the Docker-group equivalence — remains an
  operator deployment decision.