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

## Check-receipt extension

Base for this extension: Rust Core draft c964b25f117d31c5db6a4bfc107c0288ce450e336117ae17a62594f04b5a1f8f.
The existing Supervisor and its first six tests come from 9d2b7989e22281a9be45c5339a25046f7eaad436fc9c8646ee90da4ae98df6fd.
The reference is the unchanged Python implementation in 23610a0c.

Keep transport and authorization outside the decision engine. For an already
authorized check, use the verification attempt ID, never the owner's capability.
The caller supplies the approved profile, Git binding and limits at the Broker
boundary. The library produces only the operation and lookup identity, not argv,
an image, a socket path or a production launch. It does not publish a verdict or
replace SQLite, the Broker, the queue, or permission checks.

One request ticket per check may be outstanding. A lost start reply prompts a
status lookup by the original check key, never a speculative second start.
Once a worker is known use only its ID. Cancellation can overtake a blocked
start. Poll for the final result: a cancellation acknowledgment can precede
the end of the launch. The caller owns deadlines, backoff and reconciliation;
a permanent loss of contact does not discharge a reservation. The durable
completion callback must confirm the same current attempt before a slot is
released. A passed process is not a verified Git tree or an approved review.

A test-only oracle collects only typed receipts from the Python BrokerService
in a private temporary directory with fixed test inputs, local Git staging,
real admission, SQLite and audit. No Docker CLI, socket, network or candidate
command is used. It is not a wire, resource, container, recovery or release test.
