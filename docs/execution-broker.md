# Execution Broker — security and performance

This document records the secure execution loop merged with PR #177 and
hardened further on 2026-12-07: a separate **Execution Broker** between
the hardened MCP Lab Core and isolated **Docker Workers**, reached over a
local Unix Domain Socket. It is the security and performance report for that
change; work status stays in `ROADMAP.md` and requirements in the OpenSpec
specs.

## Architecture

Three levels, one responsibility each:

- **MCP Lab Core** (hardened container): MCP tools, orchestrator, Beads
  ownership/attempt fencing, SQLite run state, policy, audit, queues. It never
  holds the Docker socket, never gets arbitrary host filesystem access, and
  never runs an arbitrary shell command. For a Docker-backed worker it stages
  the run's work area under the shared execution root and asks the broker.
- **Execution Broker** (target: separate non-root Compose sidecar; current systemd template is only a temporary adapter, `mcp_lab.broker`): a
  Unix Domain Socket server with a minimal typed API (`worker.start`,
  `worker.status`, `worker.cancel`, `worker.result`, `health`). It authorizes
  every request, launches and supervises one container per task through a
  fixed argv template, enforces limits, audits every operation, cancels, and
  recovers after a crash. It is scoped to the execution root.
- **Docker Workers** (per-task containers): the isolated execution, with the
  qualified hardening in `mcp_lab.docker_worker` (no network, read-only root,
  dropped capabilities, non-root user, resource limits, disposable work area).

Execution modes are unambiguous and fail closed. The deployment template
selects hardened broker execution (`MCP_LAB_EXECUTION_MODE=broker` plus
`MCP_LAB_BROKER_SOCKET`); broker mode is also the default, so a missing
socket is an explicit configuration error and there is **no fallback** to
direct Docker execution. Direct Docker execution exists only in an
explicitly selected local development mode
(`MCP_LAB_EXECUTION_MODE=direct`). `docker_worker` is the broker's execution
backend, not a parallel launcher; the bounded local (non-Docker) check path
is a separate, already-bounded mechanism inside the Core and is unchanged.

## Host-visible staging

The default private Broker home is `<execution_root>/broker-home`, created as
an owner-only directory (0700). It is deliberately not placed under a
container-private `/tmp`: Docker resolves bind-mount source paths on the host,
so a future Compose sidecar must mount the execution root at the same absolute
path inside the Broker container. Startup reconciliation removes stale
`staged/` content after a crash; graceful shutdown removes the private home.

This establishes path identity only. It does **not** qualify a Compose Broker:
rootless UID/GID mapping, access to the rootless Docker socket and the
metadata-only Git ACL boundary still require disposable host E2E coverage.

## Security model

Threats and the controls that answer them:

- **Compromised or malicious Core client.** The broker does not trust the
  client. Every request is authorized: the operation must be allowed, the
  Refusals are typed and audited. In addition, every worker checkout must
  **prove its provenance** against Git-provenance forgery. Required signals,
  all bounded fixed-argv Git probes:
  1. a standalone Git repository shaped exactly like the coordinator's
     depth-1 staging fetch: shallow history (`.git/shallow`), no configured
     remotes and no foreign object store through `.git/objects/info/alternates`;
  2. the fetch source recorded in `.git/FETCH_HEAD` references the registered
     workspace root, and its recorded commit equals HEAD;
  3. the HEAD commit exists both in the checkout's own object store and in
     the registered workspace object store;
  4. every difference from HEAD is a staged index change — the legitimate
     candidate is applied with `git apply --index`, so unstaged worktree
     modifications and untracked files mark hand-forged content;
  5. the checkout's tree equals the **per-attempt verified tree** the Core
     declares in the request (`expected_tree`, mandatory): the worker only
     ever executes the content authorized for that workspace and attempt,
     and the declaration is part of the audited request digest.
  An adversarial probe confirmed refusals for: forged FETCH_HEAD under a
  foreign HEAD, recorded-commit/HEAD mismatch, tampered HEAD metadata, a
  borrowed object store via alternates, forged worktree content under a
  valid HEAD, same-commit foreign content, workspace-B content under a
  workspace-A identity with rewritten provenance, a missing or malformed
  tree declaration, a patch changed after fixation, another attempt's
  checkout under a different declaration, and a staging mutation landing
  in the probe-to-copy window.
  Content beyond these signals is pinned by a broker-private staging copy:
  before the Docker bind mount the checkout is copied into broker-owned
  storage; the copy's pinned Git state (HEAD commit, tree, working status)
  must equal the original read at staging time, must match the declared
  verified tree, and must satisfy the staged-only invariant — so any
  mutation between probe and mount fails closed. The worker then mounts the
  frozen copy, never the coordinator-owned staging directory. Symlinked
  `.git`, foreign fetch sources, non-repositories and escaping paths are
  refused; content symlinks are preserved as symlinks and resolve only
  inside the isolated container filesystem.
  **Trust boundary and threat model.** The staged content is created only by
  the Core (attempt staging directories are Core-owned); no MCP tool exposes
  a checkout or staging path to a client — `dev_submit` carries a patch or an
  executor the Core applies itself to the run's own workspace checkout, and
  untrusted candidate content is contained by the isolated worker by design.
  Reaching a staging directory therefore requires Core compromise or host
  access at the Core/broker uid, which is a host-level compromise outside
  this boundary. The remaining structural limit is correspondingly narrow:
  a compromised Core can declare a forged `expected_tree`, because the
  intended candidate is known only to the Core; the declaration is audited
  per attempt, and containment remains the isolated worker, the frozen
  verified copy and Core-owned staging.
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
  limits, plus an **independent aggregate admission** inside the broker:
  atomic reservations against broker-owned totals for concurrent workers,
  CPU, memory and PIDs (`broker_reservations` in the broker SQLite store).
  The broker refuses over-budget requests even against an unbounded
  coordinator; reservations are released exactly once on completion,
  launch failure, cancellation and timeout, and a restarted broker
  reconciles every persisted reservation as orphaned (no budget leak after
  SIGKILL). Concurrent connections are bounded (16) with dead-thread
  pruning, and the coordinator's broker client carries a finite deadline.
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

## Worker launcher baseline

When the Docker launcher returns a result for a new, non-cancelled Broker
attempt, the existing private `worker.start` audit row includes a
`worker_launcher_baseline` detail. It links the Worker ID to the verified
staged Git HEAD and tree, validated limits passed to the launcher, and
observed state and exit code. This records a launcher attempt, not proof
that a container ran: the Docker CLI can fail before creating one.
`launcher_elapsed_ms` is monotonic time around the launcher, including its
own Docker setup and cleanup. It excludes Broker admission, checkout staging
and persistence, which the existing request `duration_ms` still includes.
Duplicate starts, refused requests, cancelled workers and launcher exceptions
do not add timing samples. No commands, paths or Worker output are added to
the sample, and the Broker and MCP responses are unchanged.

The limits are requested bounds, not measured CPU or RAM usage or proof
that a rootless daemon applied every controller. An exit code is not proof
of an OOM kill or a timeout. This diagnostic adds no daemon calls or
resource-selection policy.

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

Dedicated Broker socket directory (2026-12-11). The Broker mounts the rootless
daemon's socket directory at /run/docker-host, so the daemon must create the
socket inside that directory persistently. A one-off bind of the default
/run/user/1000/docker.sock does not survive a daemon restart: the new socket is
a new inode, while the bind keeps referencing the old (deleted) one, and the
Broker then fails with "Cannot connect to the Docker daemon". Install
deploy/docker-rootless-socket.conf as a systemd user drop-in for the rootless
docker.service: it makes the daemon listen on
/run/user/1000/mcp-lab-docker/docker.sock and recreates the setgid directory
before the daemon starts, so the socket inherits the Broker group. The prepare
script's validate_socket_directory then sees a live socket on every run, and
the Broker regains Docker access after any daemon restart.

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
(2026-12-07). That historical probe used the host-adapter default `--user 0:0`.
The Broker now exposes `--rootless-worker-user` so a Compose sidecar can run
Workers as its own mapped non-root UID/GID (for example `65532:65532`). The
sidecar must use the same mapped identity for Broker-owned staging and Worker
access; a regression test covers this handoff, but it is not yet qualified on
the target deployment host. Production is not switched to rootless until an operator
makes the deployment decision. The residual risk of the rootful path
(Docker-group access is host-root-equivalent) is mitigated by the broker's
narrow fixed-argv surface, per-request authorization, path confinement, audit,
and the absence of privileged containers; rootless (or daemon `userns-remap`)
is the documented path to remove that equivalence.

## Docker-only sidecar: rootless identity and ACL requirements

A Compose sidecar can preserve worker bind paths when the project catalog,
execution root, state and Broker socket directories are explicitly mounted
at identical absolute paths in Core and Broker. Path identity is not a reason
to require a host process.

The real constraints are rootless UID/GID mapping and two independent access
boundaries. Container UID 65532 does not equal host UID 65532 under rootless
Docker: the active daemon's `uid_map` and `gid_map` must be read and used to
derive the mapped host identity. The Broker must run as an unprivileged
mapped UID, not namespace root. That identity needs read/traverse access to
registered workspaces and write access only to `.git/objects`, `.git/refs`
and `.git/logs`; worktree files, the real Git index, repository config,
hooks and credentials remain non-writable.

Only the Broker sidecar may mount the rootless Docker socket. Its access must
be restricted to the mapped Broker identity and survive socket inode
recreation after a daemon restart. A restrictive rootless-daemon socket
group/umask is the first mechanism to qualify; a per-UID ACL is an alternative
only if it can be maintained without a privileged persistent MCP Lab host
helper. World-writable sockets, rootful Docker-group access, privileged
containers, host networking and a Docker socket in Core are not acceptable.

The existing `deploy/mcp-lab-broker.service` and host ACL script are
temporary development adapters, not production deployment. The Compose
sidecar design and its required identity/socket/ACL probes are specified in
[OpenSpec](../openspec/changes/archive/2026-12-11-harden-execution-boundaries/design.md) and
[ADR 0028](adr/0028-docker-only-rootless-broker-sidecar.md). No Docker-only
rollout is qualified until the full set of checks passes on the target
rootless deployment host.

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
  deployment host with the native Beads integration test executing.
- The production Compose topology is asserted to mount no Docker socket into
  the Core (`CoreHasNoDockerSocketTests`).
- Real-container qualification on the deployment host with the pinned worker image:
  a worker ran end to end through the broker and returned a bounded result
  (`1234+5678` → `6912`); a network probe inside a worker failed (no network,
  exit 1); the audit trail recorded the operations; and cancelling a live
  worker terminated it (`state: cancelled`). `ALL_QUALIFICATION_CHECKS_PASSED`.
- 2026-12-07 real-container re-qualification on both daemon modes with the
  worker image: rootful (coordinator host) and rootless (deployment-host user daemon)
  each passed 13/13 checks — bounded result, mode-aware container user
  (rootful: explicit host uid; rootless: `--user 0:0`, namespace root mapping
  to the host user), host-user-owned execution root readable under rootless,
  empty capability set, memory limit enforced, network isolated, idempotent
  duplicate start, live cancellation with container removal, audit trail and
  allowlist refusal.

## Remaining work

- Production topology migration remains open. `compose.yaml` defines the
  fail-closed Core service; `deploy/compose.minipc.yaml` currently contains
  only the host-specific Core binds. The Broker systemd unit is an unqualified
  temporary adapter, not a Docker-only production topology. Implement the
  Compose sidecar from the same image/revision as Core, with rootless socket
  access, mapped non-root identity, metadata-only Git ACLs and identical-path
  binds. Do not install the host unit or switch the live deployment before
  the rootless socket-restart, worker, publication and rollback checks pass.
- Rootless worker integration is implemented, unit-tested and qualified
  against a real rootless daemon (2026-12-07). Switching production to
  rootless — which removes the Docker-group equivalence — remains an
  operator deployment decision.

## Hardening qualification (2026-12-07, second round)

Real-runtime qualification against the local rootful daemon (Engine 29.10.1,
cgroup v2) and the image rebuilt from the checkout: 19/19 worker/broker
checks (limits visible and enforced with committed pages, PID cap enforced,
network isolation, read-only rootfs, zero capabilities, non-root user,
cleanup, connection cap with typed denial, thread pruning, client deadline,
`pids_limit` forwarding, audit trail, workspace/checkout refusals, SIGKILL
crash recovery with orphan-container removal and idempotent retry). The
hardening round added: aggregate admission refusal of an extra concurrent
worker with budget recovery and no reservation leak, foreign and non-git
checkout refusal with a positive control, SIGKILL with a held reservation
reconciled on restart (container removed, reservations cleared, intent
interrupted), and a four-worker mass parallel launch completing within the
concurrency budget with no leftovers. Full unit suite: 554 tests pass (2
environment-gated skips), including the execution-mode, admission and
binding regression coverage.
## Final security closure (2026-12-07, fourth round)

The binding was strengthened from object-store membership to content-level
guarantees: every checkout must also record the registered workspace root as
its fetch source (`.git/FETCH_HEAD`), and before the Docker bind mount the
broker copies the checkout into private 0700 storage whose pinned Git state
(HEAD commit, tree, working-tree status — tracked modifications, index
changes, untracked files) must equal the original read at staging time. The
worker mounts the frozen copy, never the coordinator-owned staging directory,
so substitution between probe and mount fails closed; orphaned staging copies
are cleaned during reconciliation. Parallel requests cannot oversubscribe the
aggregate budgets (four concurrent requests against a budget of one admit
exactly one); concurrent binding probes use per-attempt checkouts, matching
the coordinator's staging model, and fail closed on a shared-checkout index
lock instead of racing.

Real-runtime results after these changes: hardened topology end to end
**without root** (host broker process + Core container with identical-path
binds) passed 15/15 — UDS 0600, no Docker socket or direct daemon access
inside Core, a real workflow run whose worker executed the registered
project's sources through the broker (status verified), SO_PEERCRED uid in
the audit trail, complete cleanup, and both negative paths (broker stopped,
missing socket) failing explicitly with no direct-Docker fallback. Worker/
broker real-runtime regression re-passed 19/19 and hardening checks 11/11;
the full unit suite passes 560 tests (2 environment-gated skips).
`deploy/mcp-lab-broker.service` passes `systemd-analyze verify`; its only
outstanding items are deployment-host prerequisites (service user, CLI
installation, host paths). Residual risk, documented: a coordinator
compromised at the broker's own uid is a host-level compromise outside this
boundary, and production topology migration remains an operator decision.


## Local Git publication

The broker exposes one additional named operation, `workspace.git.publish`. It is not a shell or a general Git proxy. The Core sends a bounded base64 candidate patch, the registered `workspace_id`, the verified base/tree hashes, the run and attempt IDs, and `confirmed=true`. The broker accepts only a registered workspace below its configured `workspace_root` (the same catalog as `MCP_LAB_PROJECTS_ROOT`) and requires the resolved Git common directory to remain inside that catalog as well. This permits linked worktrees whose shared repository metadata is also inside the catalog, but rejects a `.git` file that redirects writes to an external repository.

The operation uses a temporary `GIT_INDEX_FILE` under the broker's private data directory. It applies the patch with `git apply --cached`, enumerates candidate paths, validates repository-relative paths and regular-file modes, checks the candidate paths against dirty, untracked and ignored user files, and requires `git write-tree` to equal the independently verified tree hash. It also requires the current `HEAD` to equal the recorded base commit.

On success it creates a commit with the verified tree and the recorded base as its sole parent, then creates the deterministic branch:

```text
mcp-lab/run-<run-id>-attempt-<attempt-id>
```

Ref creation is create-only (compare-and-swap against an all-zero object ID). A retry returns the existing commit only when its parent and tree match exactly; a conflicting ref is never moved. The operation never checks out files, changes `HEAD`, writes the source worktree, or uses the user's real index. It writes Git objects plus the new branch ref/reflog and records a broker audit receipt. Candidate paths that intersect dirty, untracked or ignored local data cause a fail-closed refusal.

The broker service needs a separate `workspace_root`; `execution_root` remains the private staging area for workers and is not the project catalog. Configure `MCP_LAB_PROJECTS_ROOT` in the broker service to match Core. The broker runs as UID 65532 by default and needs write access only to each repository's `.git/objects`, `.git/refs` and `.git/logs`. Prepare those ACLs once from the MCP Lab checkout:

```sh
sudo bash scripts/grant-git-publish-acl.sh /path/to/project-catalog
```

The script does not grant write access to project files or the user's index. If the broker lacks the required metadata ACLs, `workspace.git.publish` fails with a remediation message. The Core MCP tool additionally requires the current attempt lease and explicit user confirmation before calling the broker.

## Optional language Workers

Keep the existing Python and project-specific profiles. The opt-in
`deploy/compose.languages.yaml` overlay adds three profiles and their
exact image IDs to the Broker allowlist. It requires no additional mount,
secret, network access or model-supplied command. A missing pin, mutable
tag or existing profile with the same ID causes configuration to fail.
The operator can keep the existing workspace defaults.

| Profile | Fixed offline check |
| --- | --- |
| `node-test` | Node 22 loads `*.test.js`, `*.test.cjs` and `*.test.mjs` directly under `test/` and `tests/` in one process. A passing TAP test is required. |
| `rust-test` | Cargo runs `test --locked --offline --jobs 1` from the repository root with a disposable target directory. At least one test must pass. |
| `mixed-test` | Runs both checks and Python unittest discovery under `tests/`. Every suite must pass with at least one successful test. |

Each language profile requests one CPU, 1 GiB memory and a 180-second
end-to-end worker deadline. The Broker still enforces admission, checkout
integrity, offline execution and independent review. A project with different
entry points or resource requirements can retain its own operator profile.
Provide locked dependencies ahead of time, for example with vendored Cargo
sources. The Worker never installs dependencies from the network.

### Build and pin images

Use the reviewed release's `Dockerfile.worker` and an empty, operator-owned
build context. Each image inherits the installed Python runtime, Git,
`timeout` and the trusted reviewer. Start with immutable, compatible source
images for the same platform. The tested Linux amd64 toolchains were Node
22.23.5 and Rust 1.99.1 on Debian Bookworm. The initial Rust stage installs
Debian linker packages and may require network access during the build.

```bash
set -euo pipefail
empty=$(mktemp -d)
for lang in node rust mixed; do
    docker build -f Dockerfile.worker --target "$lang-worker" \
        --build-arg LAB_IMAGE="$LAB_IMAGE" --build-arg NODE_IMAGE="$NODE_IMAGE" \
        --build-arg RUST_IMAGE="$RUST_IMAGE" --build-arg RUST_TOOLCHAIN="$RUST_TOOLCHAIN" \
        -t "mcp-lab-worker:$lang-$release" "$empty"
done
rmdir "$empty"
```

Set `release` to a unique release label. Set `RUST_TOOLCHAIN` to the exact
directory in the Rust source, such as `1.99.1-x86_64-unknown-linux-gnu`.

**Optional: build the three initial images in one Bake invocation.** Use
Buildx 0.39.1 or later and the native host's default builder, with all three
source images available to it by verified `repository@sha256:…` references.
Set `WORKER_PLATFORM` to the host's `linux/amd64` or `linux/arm64` and use a
distinct `release` for each architecture. From the reviewed checkout:

```bash
(
    set -euo pipefail
    plan="$PWD/deploy/workers.bake.hcl"
    work=$(mktemp -d)
    trap 'rm -f -- "$work/Dockerfile.worker"; rmdir -- "$work/context" "$work"' EXIT
    mkdir "$work/context"
    cp Dockerfile.worker "$work/"
    export LAB_IMAGE NODE_IMAGE RUST_IMAGE RUST_TOOLCHAIN WORKER_PLATFORM
    export WORKER_RELEASE="$release"
    (cd "$work" && docker buildx bake --builder default -f "$plan" --print workers)
)
```

Review the plan, then rerun the block without `--print` to build and load the
three images locally. It does not publish images or enable profiles. Use the
individual build commands above if the builder cannot resolve the digest-pinned
inputs. Qualify and pin each result on its own architecture as usual.

For a previously qualified language image with the same OS, Python ABI,
architecture and component manifest, refresh its installed runtime and
reviewer without reinstalling its toolchain. Verify the source image IDs
before building and repeat this step for each language.

```bash
empty=$(mktemp -d)
docker build --network=none --pull=false --provenance=false -f Dockerfile.worker \
    --target refresh-worker --build-arg LAB_IMAGE="$LAB_IMAGE" \
    --build-arg WORKER_IMAGE="$PREVIOUS_WORKER_IMAGE" \
    -t "mcp-lab-worker:$lang-$release" "$empty"
rmdir "$empty"
```

Inspect the images on the daemon used by the Broker. If the builder and
Broker use separate daemons, transfer the three IDs first. For example, on
the deployment host use the dedicated socket without changing the default context.

```bash
set -euo pipefail
endpoint=unix:///run/user/1000/mcp-lab-docker/docker.sock
for lang in node rust mixed; do
    id=$(docker image inspect --format '{{.Id}}' "mcp-lab-worker:$lang-$release")
    docker image save "$id" | docker -H "$endpoint" image load
    test "$(docker -H "$endpoint" image inspect --format '{{.Id}}' "$id")" = "$id"
    printf 'MCP_LAB_%s_WORKER_IMAGE=%s\n' "${lang^^}" "$id"
done
```

### Enable explicitly

Use the three printed `MCP_LAB_*_WORKER_IMAGE` values in the deployment's
untracked `.env`. Append the absolute path to the overlay to the existing
`COMPOSE_FILE`, keeping all earlier selections in order. A deployment-host example
using an illustrative checkout path follows.

```dotenv
COMPOSE_FILE=/srv/mcp-lab/compose.yaml:/srv/mcp-lab/deploy/compose.minipc.yaml:/srv/mcp-lab/deploy/compose.languages.yaml
```

Generic deployments must first configure at least one base operator
profile via `MCP_LAB_TEST_PROFILES_JSON` and set `MCP_LAB_REVIEWER` for
review. The deployment-host configuration already provides `python-unit` and
`selfhost-proof`. Check `docker compose config --quiet` and use the normal
confirmed rollout procedure to apply the selected configuration. Verify
`dev_test_profiles(workspace_id)` still lists the base IDs and default.

Use `dev_claim` with the selected profile ID for each task. For combined
work, submit the combined preview as a new candidate on the same base with
`mixed-test`, then review the resulting tree before any approved publication.
To disable the overlay after active attempts have finished, restore the
previous file selection and remove only the three pins from `.env`.

On 2026-12-14 a disposable Linux amd64 Broker verified four concurrent
sessions on one mixed repository, then independently reviewed the combined
candidate and published its exact tree to a disposable local branch. This
fixture covered the supported layouts without third-party dependencies.
Each production daemon, dependency set and architecture needs its own check.
