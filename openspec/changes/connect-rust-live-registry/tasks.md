## 1. Native observation

- [x] 1.1 Reproduce missing live reads with disposable state and a bounded test Broker.
- [x] 1.2 Implement opt-in native observation and protect the maintenance barrier.
- [x] 1.3 Verify status, permissions, refusal cases and ordinary fixture behavior.
- [x] 1.4 Compare production read results on an isolated endpoint and record remaining cutover gates.

## Verification

- Source 658458b2cd9e8f6af36b5579ee7c2f8d8f02a8c1fedc74e2df6ccf8d7096b4a1.
  Rust tests passed (111, six ignored), formatting and Clippy passed. The isolated
  build passed five observer tests, eight stdio checks and nine release-gate tests.
- A synchronized operator comparison against 23610a0c found identical ordered
  workspace and project responses, registry counts, host slots, reservation
  counters, limits and effective slots. Free memory varied between samples.
  The private socket refused session creation. The operator journal holds the
  image and isolated observation receipt. No production routing changes.
- The disposable Broker integration also checks denied UIDs and verifies no
  worker reservation or execution intent. Python is only an independent oracle.
- Release gate returned 3. Complete invocation and permission checks, native
  Beads ownership, authenticated HTTP and tunnel, Broker/Worker execution,
  Compose cutover and recovery remain open. No fallback or dual writes.
