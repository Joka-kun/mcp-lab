# Tasks: Scale execution parallelism and operational diagnostics

## 1. Coordinator scaling

- [ ] 1.1 Replace the fixed one/two slot restriction in `work_queue` and the CLI with an operator-configurable slot count (`0` = automatic, any integer `1..256` otherwise) and one pool-based dispatch path with dynamic slot refill. Acceptance: `jobs=0` resolves through capacity detection; `jobs=N` runs N concurrent verifications; `jobs=257`, `-1` and `2.5` raise a typed error; the existing two-slot and once-only tests pass unchanged in behaviour; the sequential special case is gone.
- [ ] 1.2 Add the compact resource controller (`resources.py`): cgroup v2 `cpu.max`/`memory.max`/`memory.current` with cgroup v1 fallback, `MemAvailable`, and state-directory `statvfs`; derive concurrent capacity from the per-run container budget (1 CPU, 512 MiB, 256 MiB tmpfs) clamped to at least one slot; conservative fallback when sources are unreadable. Acceptance: parsing tests for cgroup v2, v1, `max`-quota and missing files; capacity maths tests; `docker_worker` emits its container flags from the same budget constants.
- [ ] 1.3 Apply admission control before every run start: re-probe capacity when a slot frees; when one more run does not fit, dispatch nothing and leave the run `queued` (backpressure, no failure, no loss). Acceptance: unit test with a fake capacity probe showing queued runs are preserved and dispatched once capacity returns; crash-recovery scan behaviour unchanged.
- [ ] 1.4 Graceful shutdown: SIGINT/SIGTERM stop new dispatch, in-flight runs finish, the worker lock releases, exit status reflects observed failures. Acceptance: signal/stop-flag test; a coordinator killed mid-run is still recovered by the next scan.

## 2. Operational diagnostics

- [ ] 2.1 Extend status/diagnostics: SQLite schema version and MCP interface version constants plus SQL-backed queue accounting (queued count, running count) in the lightweight snapshot; build Git SHA resolved by a bounded `git rev-parse` only on the operator `doctor` path. Acceptance: field tests for the snapshot and doctor; the MCP status snapshot adds no subprocess; counts are exact for a fixture queue.
- [ ] 2.2 Keep clients independent of containers in the reported model: document and test that N connected MCP sessions share execution state through SQLite without occupying worker slots. Acceptance: concurrent-session test (16 sessions initialize and list tools against one state directory) plus accounting showing queued/running/slots separately.

## 3. Qualification

- [ ] 3.1 Measure on the mini-PC: queue throughput and per-run latency for 1/2/4/8 concurrent workers, and 16 concurrent MCP client sessions; record raw numbers and the exact Git SHA in the ROADMAP. Acceptance: reproducible measurement command and recorded outputs; no percentage claims without paired before/after numbers.
- [ ] 3.2 Full unit/integration suite and strict OpenSpec validation at the qualification SHA; update ROADMAP and close this change. Acceptance: all tasks checked with evidence; strict validation passes; remaining blockers recorded honestly.