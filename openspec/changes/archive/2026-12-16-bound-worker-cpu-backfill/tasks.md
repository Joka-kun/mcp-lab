## 1. Qualification

- [x] Reproduce a CPU-wide job bypassed by staggered runnable work.
- [x] Bound backfill without bypassing admission or growing the scheduler's
  persistence. Keep normal polling and homogeneous workload throughput.
- [x] Verify the limit, disabled mode, cancellation/backoff, and reduced
  capacity using disposable SQLite-backed fixtures.
- [x] Record local tests and strict native OpenSpec validation.

Local deterministic SQLite fixture: 32 small jobs and one CPU-wide job,
with two slots. Unlimited backfill starts the wide job at simulated 64 s;
an explicit limit of 8 starts it at 18 s, with total simulated makespan
73 s versus 75 s. These are scheduling-model times, not Docker measurements.
