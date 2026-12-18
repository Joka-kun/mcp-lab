## Context

Base 467d18a8c8b9c3c7570b8cb759f73f31b99f440725a59b95cbf6f25363e00bca. The native CLI opens embedded Dolt lock files for writing even with --readonly. No live database can be read via a private overlay without coordination.

## Goals / Non-Goals

Exercise real native ready and search semantics. No independent task ledger, production activation or native mutations.

## Decisions

Require a closed, private fixture snapshot with a registered canonical UUID and one pinned executable. Use descriptor-relative directory selection, a sealed binary, temporary overlay, fixed CLI arguments and bounded execution. Never use a caller path. No network or Python fallback. Reject mutation when a native snapshot is selected.

## Risks / Trade-offs

An overlay does not synchronize with live Dolt writers. Confine it to offline qualification inputs. Real task writes require the shared maintenance barrier, per-workspace lock and a single native owner before cutover.
