# Design: worker dispatch lifecycle experiment

Baseline: main `23610a0c907c541ba7b703b0ae49f7ec73048753a81c4f70649ea98e1c3d4502`.
`mcp-lab workflow worker` enters `work_queue` in `src/mcp_lab/orchestrator.py`. Use the existing boundary: reserve before dispatch, stop admitting on shutdown, collect completions, and return failure if a run failed. Do not copy queue scanning, backfill, CPU/memory/PID accounting or Broker admission. Container startup and checkout verification in `docker_worker.py` are separate.

The experiment's caller supplies a finite positive slot limit and passes only already-authorized run IDs. A single mutable supervisor serializes reservation, stop and completion. A reserved ID remains in flight even if launch has not happened yet. A completion can free only its own reservation. The adapter must report a failure if dispatch cannot start and must not report completion while work is still in flight. This is bookkeeping, not a process or container cleanup guarantee.

On stop, derive Draining while reservations remain and Stopped when none remain. An idle stop reaches Stopped immediately. Only Stopped has an aggregate exit status. A clean status means that no accepted completion reported failure, not that any candidate was verified. A lost completion must not masquerade as an orderly drain. The library stores no outcomes for individual runs and has no access to the run journal, Beads, the filesystem or the network.

Run the experimental entry point on synthetic IDs from the repository root:

```sh
cargo test --locked --offline --manifest-path experiments/worker-rs/Cargo.toml
cargo clippy --locked --offline --manifest-path experiments/worker-rs/Cargo.toml --all-targets -- -D warnings
```

Real signal delivery, `--once` scan semantics, queue/intake failures, maintenance barriers, durable recovery, resource admission, native Broker/Docker and end-to-end entry-point parity are intentionally not qualified here. A later adapter must reuse these existing boundaries. Do not deploy or replace the Python dispatcher with this experiment.
