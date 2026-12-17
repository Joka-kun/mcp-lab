## Implementation

- [x] Persist and import run state, record transitions and fence completion.
- [x] Recover queued work and run executable stages in an isolated Docker container.
- [x] Verify recovery, isolation and existing workflow compatibility.
- [x] Qualify bounded parallel local execution, backup and rollback from disposable state based on 91f5ef3f.
- [x] Bound scheduled futures by the configured slot count and verify refill while a peer is active.
- [x] Page the ready queue without holding a SQLite reader during execution. Baseline: d0b1ff5c.
- [x] Record and reconcile reviewed outcomes in the originating Beads store, including interrupted writes.
- [x] Implement a shared maintenance barrier covering every MCP Lab writer and a bounded exclusive snapshot operation.
- [x] Qualify the selected Beads snapshot under a documented quiescence boundary and reject an unverified cross-store snapshot.
- [x] Implement private staged snapshots, integrity verification and restore with retained rollback state.
- [x] Exercise concurrency, crash recovery, corruption and restoration in disposable workspaces.

Acceptance evidence: `scripts/ci/accept_workflow.sh` on the deployment host with pinned Beads 1.3.4. Managed capture rejected missing quiescence confirmation and a mismatched native destination. Managed restore rejected another workspace, restored the original one, recovered the interrupted run and exercised rollback.


Process-death evidence (base cf60875f): the coordinator tests send SIGKILL
after staging a replacement and before SQLite commits the attempt, then after
checks and before SQLite commits completion. Recovery retains the committed
input, publishes one verified result and leaves the source checkout unchanged.


Submission process-death evidence (base d5bb8d58): SIGKILL before and after
queue commit leaves two pending markers. Backup removes only the abandoned
staging, preserves the committed candidate and a legacy receipt, and a
submission retry returns the original run ID.


Interrupted review evidence (base 1ec64898): SIGKILL after the reviewer writes
output leaves a temporary Git checkout and a durable log. Backup and review
retry both remove the checkout while preserving that log and the verified
patch receipt. Retry can record an approved verdict.


Final local evidence (base ccd0c4db): 214 unit and MCP integration tests pass. On the deployment host, the Local and Hybrid acceptance script passes with native Beads, offline Docker workers, interrupted-run recovery, managed Beads and SQLite restore, and rollback. OpenSpec validates this change in strict mode.
