# Evaluate the Rust worker dispatcher lifecycle

## Why

Before moving worker dispatch to Rust, verify the smallest useful contract in isolation: a stop request closes admission, already reserved work drains, and its outcomes determine the coordinator's exit status. Stale completions must not release a current reservation.

## What changes

Add a standalone, dependency-free library experiment and a deterministic in-memory test harness. It accepts run identities that a caller has already selected and authorized. It does not choose, launch or persist work. The canonical Python worker, Broker, resource policy, SQLite, Beads and deployment remain unchanged.
