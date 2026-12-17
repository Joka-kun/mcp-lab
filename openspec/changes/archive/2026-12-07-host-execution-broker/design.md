# Design: Host Execution Broker

## Context

The Core control plane is hardened and must stay that way. Engineering
execution (verification checks and executors) currently runs as Docker
workers launched directly against the Docker socket from the coordinator.
This design inserts a separate, bounded Host Execution Broker between the
hardened Core and Docker, reached over a local Unix Domain Socket, without
adding a runtime dependency, a second orchestrator, or a parallel execution
mechanism.

## Architecture

Three levels, each with one responsibility:

1. **MCP Lab Core** (hardened container): MCP tools, orchestrator, Beads
   ownership/attempt fencing, SQLite run state, policy, audit, queues. It
   never touches the Docker socket and never runs an arbitrary host command.
   For a Docker-backed worker it stages the run's work area under the shared
   execution root and asks the broker to run it.
2. **Host Execution Broker** (separate non-root service): a Unix Domain
   Socket server with a minimal typed API. It authorizes every request,
   launches and supervises Docker workers through a fixed argv template,
   enforces limits, audits, cancels, and recovers after a crash. It is scoped
   to the execution root, never to arbitrary host paths.
3. **Docker Workers** (per-task containers): the isolated execution itself,
   with the already-qualified hardening (no network, read-only root, dropped
   capabilities, non-root user, resource limits, disposable work area).

## Decisions

### D1 — The broker is a separate OS-level service, not a library call

OS-level client checks (socket file permissions and `SO_PEERCRED` peer
identity) require a real server/client split: the broker is its own process
listening on a UDS, and the Core is its client. The socket is created
owner-only/group-restricted; the broker additionally records the peer uid/pid
of every request and can refuse identities that are not allowed. This is what
lets a hardened Core delegate execution without being handed the Docker
socket.

### D2 — Minimal typed API over the socket

Newline-delimited JSON, one request per line, one response per line, with a
small fixed operation set: `worker.start`, `worker.status`, `worker.cancel`,
`worker.result`, and `health`. Requests carry an `idempotency_key` for
`worker.start` so a retry never launches a second worker. The schema is
validated on both ends with bounded strings and strict types (the same
bounded-validation discipline as the infrastructure executor protocol), and
every field is length- and type-checked before use.

### D3 — Authorization is layered

- **OS level:** socket permissions gate who can connect; `SO_PEERCRED`
  identifies the connecting process (uid/pid) and is recorded and checkable.
- **Application level, per request:** the operation must be allowed; the
  workspace must resolve through `mcp_lab.state.resolve_workspace` (a
  registered workspace, never an arbitrary path); the worker image must be on
  the configured allowlist; the argv must be a list of strings with no shell
  metacharacters and no NUL; every path must resolve inside the execution
  root with no traversal and no symlink escape; and the limits must be inside
  the configured bounds. Any failure is a typed, audited refusal.

### D4 — The execution root is the filesystem boundary

The Core stages each run's work area (read-only base checkout, staged inputs)
under a designated execution root directory. The broker is granted access
only to that root: every path a request names is resolved and confined to it,
so neither a compromised Core nor a buggy broker request can reach arbitrary
host paths. In the current single-host verification setup the execution root
is a directory under the state tree; the production Compose topology mounts
the same root into both the Core and the broker containers.

### D5 — Workers reuse the qualified isolation, per task

Each `worker.start` creates one container for one task/attempt with the
existing hardened flags: `--network=none`, `--read-only`, `--cap-drop=ALL`,
`--security-opt=no-new-privileges`, `--init`, a non-root `--user`,
`--pids-limit`, `--memory`, `--cpus`, a bounded `tmpfs` work area, the base
checkout mounted read-only, and the staged inputs read-only. The worker runs
in a disposable copy of the checkout, returns a bounded result (stdout/stderr
capped, exit code), and the container is removed on completion
(`--rm`, plus an explicit removal on the failure/cancel paths). No privileged
containers are ever created.

### D6 — Cancellation terminates the worker, fencing keeps ownership honest

`worker.cancel` for a live worker terminates the docker CLI process group
(the bounded runner starts each process in its own session) and removes the
container, so an in-flight worker stops promptly. The cancelled attempt
surfaces as interrupted/failed in the run record; the existing attempt-token
fencing prevents a stale or transferred owner from recording a result. The
broker never writes ownership or attempt state — that stays with the Core.

### D7 — Crash recovery reconciles, never blindly replays

The broker persists each in-flight worker intent (worker id, run/attempt ids,
container name, pid, limits, idempotency key, request digest) in SQLite
before launching. On startup it reconciles: any tracked container that is
still running is inspected and removed if orphaned, and the intent is marked
interrupted. Recovery therefore cleans up leaked containers and lets the
Core's existing run recovery re-drive the work; it never replays destructive
work on its own.

### D8 — Every operation is audited before it matters

Each request produces an audit row (timestamp, peer uid/pid, operation,
request digest, workspace, image, outcome, duration) in SQLite. Audit writes
are fail-closed: if the audit store cannot record an operation that changes
state, the operation is refused rather than performed unaudited.

### D9 — Rootless finding and the minimal-privilege execution model

Rootless Docker was qualified first, per the mission. Findings on the
verification host (Ubuntu 24.04, docker-ce 29.9.3, rootlesskit 1.1.1):
unprivileged user namespaces are enabled, `subuid`/`subgid` ranges exist for
the user, the user slice already delegates the `cpu`/`memory`/`pids` cgroup
controllers, and a rootless `dockerd` can be started under rootlesskit (the
daemon initializes and can pull images). However, launching it manually
runs into host-owned runtime paths at each layer — `/etc/hosts` permissions
(restored to the standard 644), traversal of `/run/docker` for the plugins
directory, and the containerd shim socket under `/run/containerd` — because
docker-ce does not ship the `dockerd-rootless-setuptool.sh`/systemd user
service that configures those automatically. Rootless is therefore
achievable in principle but needs a systematic host runtime setup that is out
of scope to force here, and touching the shared `/run/docker` risks the
running rootful daemon.

Per the mission's fallback, the adopted model is the **minimal-privilege
alternative**: rootful Docker with the broker running as a non-root user that
needs only Docker-socket access; the broker's host-side execution surface is
a fixed argv template (it never runs an arbitrary host command); containers
carry the hardened flags above. The residual risk is that Docker-group access
is host-root-equivalent; it is mitigated by the broker's narrow fixed-argv
surface, per-request authorization, path confinement, audit, and the fact
that no privileged container is ever created. Rootless Docker (or daemon
`userns-remap`) is the documented path to remove that equivalence once the
host runtime setup is done deliberately.

### D10 — One execution mechanism

The broker is the single Docker execution path for Docker-backed workers.
`mcp_lab.docker_worker` is refactored into the broker's execution backend
(hardened container launch, parameterized by the Docker endpoint) rather than
remaining a parallel launcher the coordinator calls directly. The
coordinator's Docker path delegates to the broker client when a broker
endpoint is configured. The bounded local (non-Docker) check path is a
separate, already-bounded mechanism inside the Core and is unchanged by this
change.

## Threat model (summary)

- **Compromised/malicious Core client:** layered authorization (peer
  identity, operation allowlist, registered workspace, image allowlist, path
  confinement, limit bounds) plus audit; the broker enforces its own policy
  and does not trust the client.
- **Path traversal / symlink escape:** every path is resolved and confined to
  the execution root; symlinks are not followed out of the root.
- **Command injection:** argv-only execution (no shell), a fixed docker argv
  template, and allowlisted images; check commands run inside the isolated
  container, where the container is the security boundary.
- **Resource exhaustion:** per-worker memory/cpu/pids/timeout limits and
  output caps, on top of the existing admission control.
- **Leaked/orphaned containers:** `--rm`, explicit removal on failure and
  cancel, and startup reconciliation.
- **Stale or transferred ownership recording a result:** attempt-token
  fencing in the Core; cancellation surfaces as interrupted, and the broker
  never writes ownership.
- **Privilege escalation through Docker:** non-root broker, fixed argv, no
  privileged containers, dropped capabilities; the Docker-group equivalence is
  documented with rootless/userns-remap as the removal path.
- **Audit evasion:** state-changing operations are fail-closed on audit.

## Out of scope

- Connecting the production Compose topology to the broker (prepared, not
  connected, until qualification passes).
- Rootless Docker host setup (documented as the future minimal-privilege
  upgrade path).
- Brokering the bounded local (non-Docker) check path.