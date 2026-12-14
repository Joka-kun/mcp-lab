# Design: Docker-only rootless Broker sidecar

**Status:** Proposed; implementation and deployment are not qualified.

## Decision under evaluation

Run the existing Host Execution Broker as a second Compose service built from the same immutable MCP Lab image and revision as Core. Do not introduce a second broker binary, scheduler, task store, or execution engine. Core remains unprivileged and never receives the Docker socket. Only the Broker sidecar receives the rootless Docker socket.

The current systemd unit and ACL script are temporary development adapters only. They are not an acceptable production deployment and must not be installed as part of the Docker-only rollout.

## Topology

```text
MCP clients
    |
    v
MCP Lab Core (Compose; UID 65532)
    |  owner-only Unix socket; same UID namespace
    v
Broker sidecar (Compose; UID 65532, mapped non-root)
    |  rootless Docker socket; fixed CLI argv; image allowlist
    v
Disposable Docker Workers
```

Core and Broker use the same image digest/revision. The Broker has no host network, no added capabilities, no privileged mode and a read-only root filesystem. Its writable state, execution root and Unix-socket directory are explicit bind mounts. Worker containers retain the existing no-network, read-only-root, dropped-capability and resource-limit policy.

## Identity and filesystem model

Rootless Docker maps container UIDs/GIDs into the daemon user's host namespace. Never assume that container UID 65532 equals host UID 65532. Read the active daemon's `uid_map` and `gid_map` and resolve the exact host identity for the Broker's configured UID/GID. Reject ambiguous, missing or overlapping mappings.

The Worker must use the same mapped host UID/GID as Broker for the
broker-owned staged checkout. In the proposed UID-65532 sidecar, do not reuse
the current host-Broker rootless `--user 0:0` override: Worker namespace root
maps to the daemon account, while Broker-created staging belongs to the
mapped UID 65532. Set this with `mcp-lab broker run --rootless-worker-user` (for example
`65532:65532` when that is the Broker container identity). Prefer running
Worker as the same mapped UID/GID as Broker. The Docker daemon process must
also be able to traverse the host staging path
to create the bind mount; qualify that access separately from the container
process identity. Any ACL added for daemon bind resolution must not grant
worktree or Git-index writes.

The Broker must run as an unprivileged mapped identity. The project catalog is mounted at the same absolute path in Core and Broker and is writable only in the Broker mount. Host ACLs grant that mapped identity:

- read/traverse access to the project catalog and repository worktrees;
- write access only to each repository's Git object database, refs and reflogs (`.git/objects`, `.git/refs`, `.git/logs`);
- no write access to worktree files, the real Git index, repository config, hooks, credentials, or paths outside the registered catalog.

The Core receives a read-only project-catalog bind. The Broker's local publication operation continues to use its private temporary Git index and atomic ref creation. A negative write probe against a normal worktree file and `.git/index` is a mandatory qualification check.

The Broker UDS lives under the shared MCP Lab state bind, at one identical absolute path in Core and Broker. It remains owner-only (0600); Core and Broker use the same mapped UID so the existing peer-credential check remains meaningful. Do not expose it on TCP.

## Rootless Docker socket access

Only the Broker service mounts the rootless daemon socket. The target is a daemon-user socket, not `/var/run/docker.sock` from a rootful system daemon. The Broker must connect as a narrowly scoped mapped identity, not as container namespace root.

The socket's access mode/group or a per-UID ACL must be established through an operator-owned, persistent rootless-daemon configuration. It must survive socket inode recreation after a daemon restart. A one-time chmod, world-writable socket, rootful Docker-group membership, privileged container, host network, or Docker socket in Core is not an acceptable workaround.

The exact mechanism is an open qualification item. First test whether the rootless user service can create a group-accessible socket using a dedicated group and a restrictive umask. If it cannot, evaluate a narrowly scoped ACL reconciliation mechanism; that mechanism must not have project-catalog access and must be independently reviewed. If persistent least-privilege socket access cannot be demonstrated, stop and retain the current unqualified adapter only for development; do not claim Docker-only readiness.

## Same-path bind contract

Docker resolves worker bind sources in the daemon's host namespace. Therefore every Broker path passed to Docker must exist at the identical absolute host path:

- registered project catalog;
- MCP Lab execution/state root;
- Broker-private staging/data directories;
- any per-run checkout source.

Compose must bind each required host path to the same absolute container target in Broker. Core must see the same path for its own staging and workspace resolution. A containerized Broker can satisfy this contract; identical-path binds are not a reason to require a host process.

## Compose responsibilities

- `mcp`: MCP Core only; no Docker socket; project catalog read-only; mandatory broker mode.
- `broker`: same image/revision; fixed `mcp-lab broker run` argv; rootless socket mount; mapped unprivileged identity; project catalog read/write mount constrained by ACL; shared state and UDS path.
- Workers: launched only by Broker, from an explicit image allowlist, with existing resource and filesystem restrictions.

Do not add an extra scheduler, socket proxy, database, or management daemon unless the qualification demonstrates that the rootless socket/ACL boundary cannot be implemented without it.

## Required qualification before rollout

1. Resolve and record the real rootless daemon UID/GID maps; prove the selected container identity maps to the expected host UID/GID.
2. Prove only the Broker can connect to the rootless socket; Core and an unrelated container cannot.
3. Restart the rootless Docker daemon and prove socket permissions are recreated without a broad permission window and Broker reconnects.
4. Prove Broker can read registered workspaces, cannot write ordinary worktree files or `.git/index`, and can write only the Git objects/refs/logs needed for confirmed local publication.
5. Run worker start/status/result/cancel through the sidecar; prove network isolation, capability drop, resource limits, cleanup and audit.
6. Complete local publication and verify exact tree/parent/ref while proving the source worktree and real index remain byte-for-byte unchanged.
7. Kill/restart Broker and Docker during active work; verify orphan reconciliation, UDS recreation, reservation release and safe retry.
8. Verify Core has no Docker socket, no host network, no added capabilities and no direct-Docker fallback.
9. Exercise upgrade and rollback using one image digest for Core and Broker; reject version skew.

Until all checks pass on the target rootless deployment host, the sidecar is a design candidate, not an implementation claim.