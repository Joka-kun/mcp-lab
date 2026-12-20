## Why

A newly registered live workspace cannot create its first Beads task because the native client requires an existing store. The live Codebase Memory adapter also assumes a checkout-local installation layout that is unavailable in the isolated Core. Installed component artifacts remain candidates until native workflows have been verified.

## What Changes

- Provision a private native Beads store on the first authorized task creation, using the existing staged owner initialization and live coordination gates.
- Resolve Codebase Memory artifacts and managed state from the live deployment layout, preserving revision-bound receipts and bounded coverage checks.
- Return bounded harness-independent workspace context and committed entry points.
- Run an isolated workflow coordinator and verify candidate diffs against a synthetic base.
- Record native qualification evidence for the pinned developer components and preserve the distinction between installation, integrity and qualification.

## Impact

Base `202de0f33807854d91cc22b5df3ff79e52676fde89237be48556315a2944c5d4`. Changes affect the Rust Core, its tests and the pinned component manifest. Existing source stores and registered workspaces are preserved. Production rollout remains a separately confirmed operation.
