# Change: Serialize concurrent component installation

## Why

The artifact installer is idempotent for sequential calls, but two simultaneous bootstrap/install processes can both observe a missing target, download the same release archive and race to publish the versioned directory. The second caller can fail even though the first completed successfully. This is avoidable process churn and makes concurrent operator workflows unreliable.

## What changes

- Add a per-component/version/platform advisory lock using Linux `flock`.
- Open the lock file with `O_NOFOLLOW` and restrictive creation mode 0600.
- Require a regular file, current-user ownership and exact 0600 permissions before acquiring the lock.
- Move the existing-install check inside the lock so waiting callers reuse the verified result.
- Keep the existing staging directory, SHA-256 verification, integrity receipt and atomic directory publication.
- Add tests for concurrent callers, symlinked locks and unsafe lock permissions.

## Non-goals

- Do not add a lock service, daemon, database or third-party dependency.
- Do not add automatic repair or overwrite of corrupt installations.
- Do not change artifact pins, activation policy or component qualification.
