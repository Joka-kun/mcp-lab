# ADR 0019: Serialize project-local component installation

- **Status:** Accepted
- **Date:** 2026-12-05
- **Related:** ADR 0013 — standalone product ownership; ADR 0016 — private state hardening

## Context

The artifact installer verifies pinned release size and SHA-256, extracts only one allowlisted executable, writes a binary integrity receipt and publishes the completed version directory atomically. Sequential calls are idempotent. Concurrent processes can still both observe a missing target and download the same archive before racing to publish it.

## Decision

- Serialize installation per component version and platform with an OS advisory `flock`; do not introduce a daemon, database or third-party lock dependency.
- Keep the hidden lock file beside the versioned target so unrelated components and architectures remain independent.
- Open the lock with `O_NOFOLLOW`, create it as 0600 and validate the opened descriptor as a regular file owned by the current UID with exact 0600 permissions.
- Acquire the exclusive lock before checking whether the target already exists. Revalidate the installation receipt and binary integrity while holding the lock.
- A waiting caller returns the same verified installed binary without downloading again.
- Preserve the existing staged download, exact size/SHA-256 verification, allowlisted executable extraction, receipt and atomic directory publication.
- Refuse to overwrite an existing target whose receipt or binary integrity is invalid. Repair remains an explicit future operator workflow.
- Retain the lock file after release; unlinking it can split waiters across different inodes and reintroduce the race.

## Consequences

- Concurrent bootstrap/install calls for one target perform one download and publish one complete installation.
- Different component targets do not block one another.
- A symlinked or incorrectly permissioned lock cannot redirect or weaken the synchronization boundary.
- The installer remains a small synchronous library with no background service or new runtime dependency.
