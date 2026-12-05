# Orchestrator performance and reliability baseline

**Task:** CHAT 12 / GitHub Issue #161  
**Status:** methodology committed; executable harness and measured baseline pending  
**Scope:** orchestration overhead and recovery only. This document does not replace the existing CLI/MCP benchmark in `scripts/benchmarks/benchmark_core.py` or its methodology in `docs/performance.md`.

## 1. Measurement principles

1. Measure the orchestration layer independently from model/provider execution. Use deterministic fake executors and local temporary resources; do not call paid/live agents.
2. Time public contracts from the benchmark boundary. Do not add benchmark-only production hooks or depend on private engine state.
3. Preserve production persistence and durability settings. Do not tune SQLite, scheduler, process supervision or filesystem behavior solely to improve benchmark numbers.
4. Keep correctness assertions separate from performance measurements. CHAT 11 / #160 owns cross-interface correctness and adversarial tests; this task measures latency, throughput, memory and recovery time.
5. Record exact revision, environment, workload, raw samples and commands. A smoke run validates the harness only; it is not a performance baseline.
6. Do not infer an SLO from a small sample or a single hosted-runner observation.

## 2. Scope and exclusions

### Included

- request intake through the first executor dispatch;
- execution-store and append-only journal operations;
- deterministic scheduler throughput and queue delay;
- resource/worktree lease contention;
- local disposable worktree creation and cleanup;
- peak resident memory under bounded concurrency;
- restart and resume latency after worker-process failure.

### Excluded

- model inference, provider execution time, token generation and vendor/network latency;
- remote GitHub API calls, PR creation and hosted CI duration;
- reimplementation of CLI status, component inventory or MCP STDIO measurements already covered by PR #28;
- optimization work without a reproducible before/after measurement;
- correctness or security certification (owned by the corresponding engineering and QA tasks).

## 3. Workload and measurement matrix

| Scenario | Primary measurements | Workload |
|---|---|---|
| Intake → dispatch | accepted-request-to-first-executor-start latency; queue delay separately when exposed by the public contract | 200 independent work items per round |
| Store / journal | append, read/replay, lease acquire/release and expiry/reclaim latency | fixed 1 KiB event payload; replay windows of 100 and 1,000 events |
| Scheduler | dispatches/second, queue-wait p50/p95, maximum active workers, failure/retry counts | 200 work items; immediate and fixed 25 ms fake-executor profiles |
| Lease contention | acquire-wait p50/p95, contention/retry counts, active leases | same-resource contention plus a disjoint-resource control |
| Worktree lifecycle | create, cleanup and total duration separately | disposable local Git repository at a fixed commit; no user checkout or remote |
| Bounded-concurrency memory | peak RSS and RSS delta by concurrency level | same fixed workload; a fresh benchmark subprocess for each level |
| Crash recovery | restart-to-state-ready and restart-to-resume-dispatch time; recovery outcome counts | worker process terminated at deterministic durable checkpoints and restarted against the same temporary store |

Run concurrency levels **1, 2 and 4**. This measures the initial supported operating envelope; it does not imply that all 15 role chats should execute concurrently or that concurrency should scale linearly.

### Recovery checkpoints

Attempt these checkpoints only when the approved public contracts expose them without benchmark-specific production hooks:

1. durable dispatch intent recorded, before executor acknowledgement;
2. executor active;
3. result persisted, before verification or terminal transition.

For each supported checkpoint, run 10 independent crash/restart trials. Reset only the disposable test store and worktree between trials. If a checkpoint cannot be reached through supported interfaces, record it as unsupported; do not invent a private hook.

The benchmark records timings and observed outcomes. Duplicate side-effect prevention, idempotency, legal transitions, journal ordering and terminal-state correctness remain assertions in #160's test suite.

## 4. Reproducibility protocol

### Planned full run

The following command is the intended interface once `scripts/benchmarks/orchestrator_bench.py` is implemented. **It is not executable yet and must not be reported as a successful run at this stage.**

```sh
python scripts/benchmarks/orchestrator_bench.py \
  --profile full \
  --concurrency 1,2,4 \
  --iterations 200 \
  --warmups 10 \
  --rounds 5 \
  --output /tmp/mcp-lab-orchestrator-baseline.json
```

### Sampling

- Latency and throughput scenarios: 10 warm-ups, 200 measured operations per round, 5 independent rounds; retain every raw sample.
- Worktree lifecycle: 5 warm-ups and 30 measured create/cleanup cycles per round.
- Recovery: 10 independent crash/restart trials per supported checkpoint.
- Smoke profile: a few samples to verify setup, execution and report serialization. No performance threshold; never use smoke output as the baseline.
- Use `time.perf_counter_ns()` for elapsed durations. Record first-process/first-dispatch separately from warmed steady state.
- Measure from the caller side of the public interface. Do not include fake-executor wait time in orchestration overhead; report configured fake-executor delay separately in throughput scenarios.
- Use the normal production SQLite configuration and durability settings.

### Host and runtime metadata

Capture at least:

- exact Git revision and benchmark schema version;
- OS distribution, kernel and architecture;
- CPU model, logical CPU count, affinity and/or container CPU quota;
- memory limit and available RAM;
- Python, SQLite and Git versions;
- dependency lock/revision;
- filesystem type and location of temporary repository/database;
- workload sizes, concurrency, warm-ups, rounds and fake-executor profile;
- relevant host load or contention observed during the run.

Compare base and head only on the same reference host with matching OS/runtime, dependency lock, power/CPU quota, filesystem and workload. If these conditions differ materially, label the reports non-comparable rather than presenting a causal regression claim.

### Memory measurement

Run each concurrency level in a fresh subprocess. Capture process peak RSS / high-water mark and record the platform and units used. If a reliable RSS source is unavailable on a platform, report RSS as unavailable; do not silently substitute Python heap allocation tracing. Python allocation tracing may be included as a secondary metric only.

### Worktree isolation

Create a disposable local Git repository on the same filesystem used for the benchmark. Use a fixed initial commit and local operations only. Never benchmark by modifying the operator's checkout, existing task worktrees, remote branches or GitHub state.

## 5. Statistics and report format

For each latency series, report sample count, min, median/p50, mean, nearest-rank p95, max and all raw samples. Do not publish p99 for small sample sets.

Also report:

- throughput as completed dispatches per second;
- queue-wait p50/p95;
- peak RSS in MiB and RSS per active worker where meaningful;
- lease contention and retry counts;
- recovery duration and counts of successful, failed and unsupported trials;
- errors and incomplete scenarios, without silently dropping failed samples.

The JSON report should include a schema version, task ID, exact revision, environment, scenario/workload parameters, raw samples, summary statistics, operation counters, recovery outcomes and errors. Keep generated raw reports as run artifacts; do not commit host-specific measurements as source-controlled golden data.

## 6. Regression interpretation

The first reports establish a baseline; they do not establish product SLOs.

After a stable reference host and noise floor exist, use this **warning-only starting policy** for paired base/head rounds:

- p50 latency regression: greater than max(10%, 3 × baseline median absolute deviation);
- p95 latency regression: greater than max(15%, 3 × baseline median absolute deviation);
- throughput decrease: greater than max(10%, 3 × baseline median absolute deviation);
- peak RSS increase: greater than max(10%, 3 × baseline median absolute deviation).

Treat a warning as repeatable only when it appears in at least 3 of 5 paired rounds. Calibrate this policy against reference-runner noise before considering any blocking threshold. Do not add CI pass/fail performance gates based on this initial methodology.

## 7. Dependencies and execution gates

| Work | Gate |
|---|---|
| This methodology document | Approved structural base; may be committed independently |
| Benchmark harness | Wait for #154 (engine), #156 (executor adapter) and #157 (execution store) public contracts and integrated fake-executor path |
| Final integrated measurements | Run after #154/#156/#157 integration, using the exact integrated revision |
| CI benchmark smoke | Wait until #158 confirms that GitHub Actions jobs receive a real runner and execute steps |

The architecture contracts from #153 are authoritative. Adapt the harness to the frozen public interfaces; do not expand those interfaces or take ownership of production modules. GitHub Issues remain the task source of truth; SQLite is execution state only; no Beads or second task tracker is introduced.

## 8. Current evidence status

At this document's commit:

- methodology and measurement matrix are recorded;
- the existing CLI/MCP harness is reused, not duplicated;
- no orchestrator benchmark code has been added;
- no integrated orchestrator performance measurements have been run;
- no SLO or performance improvement is claimed;
- no CI benchmark job has been added.

The next implementation step is the task-owned benchmark harness, only after the dependencies above are satisfied.
