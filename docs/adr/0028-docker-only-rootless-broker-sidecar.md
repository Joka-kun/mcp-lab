# ADR 0028 — Docker-only rootless Broker sidecar

- **Status:** Proposed; not qualified on the target deployment host
- **Date:** 2026-12-11
- **Supersedes:** the deployment-placement portion of ADR 0027 only; execution authorization and provenance controls remain unchanged

## Context

ADR 0027 correctly separated Core from Docker authority and established the
Broker as the only worker launcher. Its deployment decision placed Broker in
a host systemd service because worker bind paths must resolve identically on
the Docker host and inside Core.

That rationale was too broad: a Compose sidecar can also preserve identical
absolute paths when the project catalog, execution root, state and socket
directories are explicitly bind-mounted at the same targets. The actual
unresolved constraints are rootless UID/GID mapping, least-privilege access
to the rootless Docker socket, and metadata-only writes to the registered
Git repositories.

The user requirement is strict Docker-only deployment. The existing
`deploy/mcp-lab-broker.service` and host ACL script are therefore temporary
development adapters, not an accepted production topology.

## Proposed decision

- Run Core and Broker as separate Compose services from the same immutable
  MCP Lab image revision. Reuse the existing `mcp-lab broker run` entrypoint;
  do not add a second binary, scheduler, task store or worker engine.
- Keep Core socket-free, network-isolated and unprivileged. Only Broker may
  mount the rootless Docker daemon socket.
- Run Broker as a non-root mapped identity inside the rootless Docker user
  namespace. Resolve its host UID/GID from the active daemon mapping tables;
  never equate container UID 65532 with host UID 65532.

- The Worker must use the same mapped host UID/GID as Broker for the
  broker-owned staged checkout. The existing host-Broker rootless
  `--user 0:0` override is not valid by default for a UID-65532 sidecar:
  namespace root maps to the daemon account, not Broker's subordinate UID.
  Configure this through `mcp-lab broker run --rootless-worker-user` (for
  example `65532:65532` when that is the Broker container identity). Prefer
  matching Broker's container UID/GID in Worker; any alternative must prove
  least-privilege read access to staging without broadening project ACLs.
- Grant Broker read/traverse access to registered project trees and write
  access only to `.git/objects`, `.git/refs` and `.git/logs`. Preserve the
  temporary Git index and atomic ref publication algorithm. Worktree files,
  the real index, repository config, hooks, credentials and out-of-catalog
  paths remain non-writable.
- Restrict rootless socket access to the mapped Broker identity and prove
  that access is restored after the daemon recreates its socket. A restrictive
  daemon socket group/umask is the first option to test; a narrowly scoped
  per-UID ACL is an alternative only if it can be maintained without a
  privileged persistent MCP Lab host helper.
- Bind every host path used by worker creation at the identical absolute
  path in Core and Broker. Broker continues to stage a frozen, verified
  checkout before asking Docker to mount it.
- Keep the existing UDS 0600 + SO_PEERCRED boundary between Core and Broker.

## Explicit non-decisions

This ADR does not authorize:
- a rootful Docker daemon or Docker-group membership;
- a world-writable Docker socket;
- `privileged: true`, host networking, added capabilities or host root;
- a Docker socket mount in Core;
- unrestricted project-tree writes from Broker;
- a second socket proxy, scheduler, database or management daemon without
  evidence that the sidecar cannot meet the requirements.

## Qualification required before acceptance

The proposal becomes accepted only after the target rootless deployment host proves:
1. correct UID/GID mapping and persistent least-privilege socket access across
   daemon restarts;
2. Core cannot reach Docker while Broker can;
3. Broker can read workspaces but cannot modify worktree files or the real
   Git index, and can write only required Git metadata;
4. worker lifecycle, resource limits, network isolation, audit, cleanup and
   crash recovery pass through the sidecar;
5. confirmed local publication produces the exact reviewed tree/parent/ref
   without changing the source worktree or index;
6. Broker/Core image upgrade and rollback preserve one revision and recover
   safely after process/daemon restarts.

Until then, the current host service template is not to be installed as a
production MCP Lab dependency, and the product must not be described as
Docker-only complete.
