## Context

Base 413529ff37018d0ba56d89d3cc91dc58254bfa9d01766b0dca03b491126dcb6d (PR #281). The canonical deployment uses a v10 rollback-journal registry and an owner-only Unix socket.

## Goals / Non-Goals

Read the operational registry and Broker directly from Rust. Keep the existing Python endpoint independent. No write operation, Python dispatch, task execution or primary cutover.

## Decisions

1. A distinct startup mode exposes only three existing descriptors. No request chooses a path or a role.
2. Take a nonblocking shared lock on the existing maintenance file before reading. Reject pending restores, symlinks, unsuitable database headers and unsupported schema. Use SQLite read-only locking with a consistent read transaction. Never mark a live database immutable.
3. Reuse the bounded Unix client and expose only public capacity. Report unavailable inputs honestly. Keep component qualification separate.
4. Isolate the observer with a read-only mount, no network and an owner-only client socket. Compare real inventory and health against the incumbent without changing routing.

## Risks / Trade-offs

Busy maintenance can briefly prevent observation. Reopen state each request. Skip capacity when identity or transport checks fail. Remove the separate socket to roll back. Native dispatch, authorization, HTTP and recovery qualification remain release blockers.
