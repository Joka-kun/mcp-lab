## Context

Base c964b25f117d31c5db6a4bfc107c0288ce450e336117ae17a62594f04b5a1f8f (PR #281). Verification is private stdio plus disposable Linux user/mount/network namespaces, not a cutover.

## Goals / Non-Goals

Exercise native writes and recovery on operator-staged private v10 copies. No live state, Docker, routing, arbitrary host paths, JSON task fallback or external transports.

## Decisions

Use the existing catalog, role checks and session MAC. Take the stable outer maintenance barrier before opening state, then a workspace lock. Read through an ephemeral overlay, provision on first validated creation and use only fixed pinned CLI calls in a networkless sandbox. Refuse competing stores. Keep workspace roots, executables, lock barrier and bundles outside the generation. Verify in staging and exchange the complete generation with one filesystem operation. Retain the former state for rollback.

## Risks / Trade-offs

Require private paths, operator-exclusive fixture ownership, a rollback-journal registry, supported filesystems and a working sandbox. Fail closed otherwise. Verify with two processes, bad receipts, rejected writes and recovery failures. This exercise cannot qualify production WAL, host delegation or independent native writers.
