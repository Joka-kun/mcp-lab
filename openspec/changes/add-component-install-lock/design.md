# Design: Serialize concurrent component installation

## Lock scope

The lock is per component version and target architecture, not global. It lives beside the target as a hidden file named from the target directory (for example, `.linux_amd64.install.lock`). Different components and architectures can install independently.

## Lock protocol

1. Resolve the product root and create/verify the private version directory using the existing path checks.
2. Open the lock with `O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW` and mode 0600.
3. Validate the opened descriptor with `fstat`: regular file, current UID, exact 0600 mode.
4. Acquire an exclusive `flock`.
5. Recheck the target installation receipt and binary integrity while holding the lock.
6. If the target is valid, return it without a network request.
7. If a target exists but is invalid, refuse to overwrite it.
8. Otherwise download and verify the pinned archive, extract only the allowlisted regular executable into a private staging directory, write the installation receipt, and atomically rename the completed directory into place.
9. Close the lock descriptor; the kernel releases the lock even if the process exits unexpectedly.

## Failure behavior

An unavailable locking primitive, symlinked lock path, non-regular lock, wrong owner, broad permissions or lock acquisition failure aborts before network access. The lock file is intentionally retained: unlinking it after unlock can split waiters across different inodes and reintroduce a race.

## Performance

Only concurrent attempts for the same target wait. Sequential idempotent installs now perform a small local lock/open/check operation and avoid downloading an artifact already installed by another caller. There is no background process or extra dependency.
