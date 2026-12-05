# Design: Bound release archive expansion

## Resource budget

- Compressed download remains capped at 128 MiB.
- The sum of declared uncompressed tar member payload sizes is capped at 1 GiB.
- The selected executable remains capped at 512 MiB.
- Tar member count remains capped at 10,000.

The 1 GiB aggregate budget is intentionally larger than the maximum selected executable to allow release archives to carry supporting files, while bounding how much data the tar reader may need to skip/decompress when walking the archive.

## Enforcement

During the existing sequential tar scan, validate each member's size as a non-negative integer, add it to an aggregate counter and reject immediately when the total exceeds the budget. This happens before path filtering and executable matching, so unrelated files cannot bypass the cap.

No archive path is extracted. The installer continues to copy only one allowlisted regular-file member into the staging directory after validating its path and size. Existing SHA-256, exact compressed byte-size, entry-count, symlink and atomic publication checks remain unchanged.

## Failure behavior

An invalid member size or aggregate expansion overflow raises ArtifactError. The caller's existing exception handler removes the staging directory and does not publish the target.
