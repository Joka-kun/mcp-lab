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

## 2. Shared read-only registry and CLI

Base 474abf8f529554233034f0f5d414bb4219943d993a835ed921aa575b0eb7b300.
On an isolated /dev/shm v10 registry, Python returned 0 for all four
commands. The Rust binary returned 2, 1, 1, 1; both MCP lists failed and
lab_status reported unavailable. The path restriction in 3e127c5 applies
to the observer as well as disposable fixtures.

- [x] 2.1 Restore observation outside /tmp without relaxing fixture containment.
- [x] 2.2 Match operator JSON and recent-run ordering, including dense event histories.
- [ ] 2.3 Check missing and locked state, interrupted writes, conflicting modes,
  schema and path failures, then rerun the Rust checks and differential oracles.

CLI and observer rehearsals use an isolated /dev/shm registry, not a live
deployment. The temporary Python oracle uses the same src/mcp_lab as main
23610a0c. Recheck on integration base
a19cb6ed8098c94f644a9287c7f5fedbdb6bbafb3d09387eff55bf218be3563a.
Run check_registry_cli.py and check_live_observer.py against the exact
candidate. Broker health requires an environment permitting local Unix sockets.

## 3. Rust observer regression suite

Base 043612981. Port the five observer scenarios to Rust, verify a real
interrupted SQLite transaction, and exercise the selected release binary
in shared CI. Registry CLI differential testing remains a separate gate.

All six live tests passed locally via cargo test --locked --test qualification
live::. The interrupted writer flushed dirty pages and exited before commit.
The observer preserved both files byte for byte. A writable connection
recovered the original workspace and the same observer resumed reading.
The shared cargo test step runs these tests against MCP_LAB_STDIO_COMMAND.

## 4. Scoped live workspace reads

Base 24f36efb9. Verify both catalogs, exact registered ID and argument
checks, isolation of state and sources, missing roots, maintenance and
symlink refusal, valid and missing receipts and unchanged fixture contracts.

Local verification passed on disposable state with 345 Rust tests including
eight observer cases, the separate 267-case matrix, both native Beads tests,
formatting and Clippy. Docker E2E now calls all three workspace operations
on the registered test repository. No production routing changes.
