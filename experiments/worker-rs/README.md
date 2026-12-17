# Worker check-receipt experiment

A private qualification harness; the Python queue and Broker remain the production
runtime. This library admits already selected run IDs into bounded process-local
slots and now includes a bounded Unix-socket client for the existing Broker.
The caller remains responsible for authorization, tree and workspace binding,
profile selection, resource limits and the durable journal.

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

The Rust Broker client uses one Unix connection per request and bounded 4 MiB
JSON-line framing, including the newline. Oversized requests are rejected during
serialization, before connecting. Connect, partial writes and partial reads share
one elapsed I/O budget; a full Unix accept backlog is an uncertain transport
failure, not a definitive admission refusal. The client derives operation and
worker identity from the current state-machine ticket, maps only typed start
refusals to definitive outcomes, and rejects inconsistent worker receipts. The Python step runs the
otherwise ignored test against eleven disposable traces from the actual in-process
Python BrokerService, replayed through a private Unix socket by the actual Rust
BrokerClient instead of a separate receipt parser. The cancellation/launch-error trace checks that an acknowledged
cancellation followed by a launcher exception can commit a failed receipt and release
its reservation. A private Git workspace, staging, reservation records, deduplication
and audit are real. Docker and the launcher are mocked. Exit 124 models a timeout;
no container timeout enforcement is measured. Inputs to the trace test exclude command
lines, images, file paths and process logs.

There is still no production Rust persistent run writer, automatic recovery after
a coordinator restart, scheduler, Docker launcher or MCP integration. The transport
speaks to the existing Python Broker; it does not replace that service. A missing
reply or lost handle never produces a clean drain. The caller must enforce backoff
and authoritative recovery. This is not a release signal.
