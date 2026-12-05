## Implementation

- [x] Persist and import run state, record transitions and fence completion.
- [x] Recover queued work and run executable stages in an isolated Docker container.
- [x] Verify recovery, isolation and existing workflow compatibility.
- [x] Qualify bounded parallel local execution, backup and rollback from disposable state based on 91f5ef3f.
- [x] Bound scheduled futures by the configured slot count and verify refill while a peer is active.
- [x] Page the ready queue without holding a SQLite reader during execution. Baseline: d0b1ff5c.
- [x] Record and reconcile reviewed outcomes in the originating Beads store, including interrupted writes.
