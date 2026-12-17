# Worker check-receipt experiment

Only a private qualification harness. The Python queue and Broker are unchanged.
This library admits already selected run IDs into bounded process-local slots.
The caller is responsible for authorization, tree and workspace binding, profile
selection, resource limits and the durable journal.

Use `Supervisor::reserve_check` with the run ID and the verification attempt ID
(not an ownership capability). `Check::take_request` yields one current ticket
for a typed operation and a lookup identity. Supply only a validated reply for
that ticket. A lost start reply requires a status lookup, never an automatic
second start. An explicit cancellation can retire an outstanding ticket.
A cancellation acknowledgment does not release the slot. There must be a final
result, or a definitive refusal before launch. The `finish_check` callback must
commit exactly that attempt before reporting success. Retry the commit on
temporary journal failure. A successful process is not a verified Git tree.

From repository root, use the locked Python environment and Rust 1.99.1:

```sh
cargo fmt --manifest-path experiments/worker-rs/Cargo.toml --all -- --check
cargo test --manifest-path experiments/worker-rs/Cargo.toml --locked
cargo clippy --manifest-path experiments/worker-rs/Cargo.toml --locked --all-targets -- -D warnings
.venv/bin/python experiments/worker-rs/check_broker.py -v
openspec validate evaluate-rust-worker-dispatch --strict --no-interactive
```

The Python step runs the otherwise ignored test against eleven disposable traces
from the actual in-process Python BrokerService. The cancellation/launch-error trace checks that an acknowledged cancellation followed by a launcher exception can commit a failed receipt and release its reservation. A private Git workspace, staging,
reservation records, deduplication and audit are real. Docker and the launcher are
mocked. Exit 124 models a timeout; no timeout enforcement is measured. Inputs to the
Rust test exclude command lines, images, file paths and process logs. The library
has no runtime dependencies. The JSON adapter is test-only.

There is no production transport, persistent run writer, automatic recovery after
a coordinator restart, scheduler, Docker launch or MCP integration. A missing
reply or lost handle never produces a clean drain. The caller must enforce
deadlines, backoff and authoritative recovery. This is not a release signal.
