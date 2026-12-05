# Change: Bound release archive expansion

## Why

The installer caps compressed download size and selected executable size, but tar scanning does not currently cap the sum of declared member sizes. A small compressed archive can declare very large unrelated members and force excessive decompression work while the installer walks to later headers. The bound must apply to the entire archive, not only the one executable copied out.

## What changes

- Add a 1 GiB maximum for the sum of declared uncompressed tar member sizes.
- Check every member, including directories' payloads and files that are not selected for extraction.
- Reject invalid negative/non-integer member sizes.
- Abort before accepting an over-budget archive and rely on the existing staging cleanup path.
- Add a regression test with multiple unselected members that exceed a small patched test budget.
- Validate the new OpenSpec change in CI.

## Non-goals

- Do not extract arbitrary archive members.
- Do not change artifact pins, redirects, executable allowlists or SHA-256 verification.
- Do not introduce a new archive library or runtime dependency.
