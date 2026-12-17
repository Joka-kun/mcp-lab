## 1. In-memory qualification

- [x] Implement bounded reservation, drain and aggregate outcome without an execution adapter.
- [x] Verify deterministic admission, stop, stale completions and failure propagation through the library's public API.
- [x] Run formatting, Rust tests, lint and strict OpenSpec validation on the experiment.

## 2. Bound check receipts

- [x] Add request identity, status, cancellation, outcome and commit gating to the existing supervisor.
- [x] Check stale replies, launch refusal, lost replies, retries, drain and journal refusal.
- [x] Compare against isolated BrokerService traces with the Docker adapter mocked.
- [x] Run formatting, tests, Clippy and strict OpenSpec validation.
