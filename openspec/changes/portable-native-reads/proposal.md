# Portable native reads

## Why

Live Beads reads fail when the registered store is a nested bind mount. Git status also rejects worktrees containing large ignored build caches.

## What Changes

Stage verified private Beads snapshots for live reads. Provide bounded tracked-only Git status when full worktree inspection is unsafe.

## Impact

Developer ecosystem read adapters and qualification. Source stores remain unchanged.
