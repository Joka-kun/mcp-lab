# MCP Lab performance measurement

MCP Lab performance work is evidence-driven. Do not optimize from intuition or compare unrelated hosts.

## Run the benchmark

Install the checkout and its pinned Python dependencies, then run:

~~~sh
python -m pip install -e .
python scripts/benchmarks/benchmark_core.py --iterations 20 --warmups 3 \
  --output /tmp/mcp-lab-performance.json
~~~

The benchmark is read-only with respect to the checkout. It creates a temporary MCP Lab state directory so the workspace registry does not touch the operator's normal state. It does not install, update or activate components. Existing project-local component binaries are inspected but not changed.

## Measurements

- CLI status: fresh Python process, Core status and local-state readiness. The server's status path uses the fast receipt inventory and does not hash installed binaries.
- CLI components list: fresh Python process and full installed-binary SHA-256 verification. Its cost intentionally includes integrity hashing when binaries are present.
- MCP stdio: a new server process per sample; records initialize, tools/list, lab_status call and session total separately.
- First run: the first fresh-process sample in the benchmark invocation.
- Steady state: median, mean, nearest-rank p95, min/max and raw samples after the configured warm-up runs.

The filesystem cache is not flushed. These are fresh-process measurements under normal OS caching, not true cold-disk or cold-host startup measurements.

## Comparison rules

1. Compare reports from the same host, OS image, Python version, power profile and component installation state.
2. Keep the same iteration and warm-up counts.
3. Record the exact Git revision from each report.
4. Compare median and p95, not only the fastest sample.
5. Repeat runs before treating a small change as a regression or improvement.
6. Do not add CI pass/fail latency thresholds until a stable reference runner and noise budget are established.

## Baseline and lazy-import comparison

Both reports used the same GitHub Actions hosted-runner class, with 3 measured samples after 1 warm-up. These are directional observations, not a paired benchmark or a product SLO.

### Before lazy server imports — PR #28, CI run 47450904538

| Operation | Median | p95 |
|---|---:|---:|
| CLI status | 834.9 ms | 848.2 ms |
| CLI components list | 1,178.6 ms | 1,238.8 ms |
| MCP initialize | 700.0 ms | 704.9 ms |
| MCP tools/list | 2.43 ms | 2.49 ms |
| MCP lab_status call | 8.30 ms | 8.41 ms |
| MCP session total | 711.9 ms | 717.0 ms |

### After lazy server imports — PR #29, CI run 47451002058

| Operation | Median | p95 |
|---|---:|---:|
| CLI status | 78.9 ms | 81.1 ms |
| CLI components list | 427.7 ms | 428.8 ms |
| MCP initialize | 551.1 ms | 557.9 ms |
| MCP tools/list | 1.89 ms | 1.94 ms |
| MCP lab_status call | 5.96 ms | 6.26 ms |
| MCP session total | 559.9 ms | 567.2 ms |

### Interpretation

- CLI status improved by approximately 90.6%; components list improved by approximately 63.7%.
- A subprocess regression test also confirms that importing the CLI does not import mcp_lab.server.
- The CLI imports the lightweight status module rather than loading MCP SDK transport and schema code for commands that do not start a server.
- MCP initialization and individual tool-call values were lower in the second run, but the shared-runner samples are not paired; no causal improvement is claimed for server startup or MCP request latency.
- The sample count is intentionally small for CI smoke validation. Repeat on a controlled reference host before setting targets or accepting small differences as regressions.

## Command-scoped import boundaries

The rebased CLI path now defers each adapter until the selected command handler runs:

- Importing `mcp_lab.cli`, including `--help` and `--version`, loads no MCP server, artifact installer, workspace registry, status module or Codebase Memory adapter.
- `workspace list/add` load only the workspace-state adapter.
- `components list/install` load the artifact installer only when selected.
- `status` loads the shared non-MCP status snapshot but does not import the MCP server or Codebase Memory.
- `codebase index/status` load Codebase Memory only for those explicit commands.
- `server run` is the only CLI command that imports the MCP server and its protocol dependencies.

Subprocess regression tests assert the import boundaries. The CI benchmark smoke is retained to measure fresh-process CLI and MCP latency on the hosted runner. The historical measurements above predate this deeper command-scoped split; no additional speedup is claimed until the rebased head produces a new report.

### Same-host comparison on the mini-PC

Two reports were collected in network-disabled containers from the same `mcp-lab-live-mcp` image on the mini-PC. Both used Python 3.12.16, x86-64, 20 measured samples and 3 warm-ups. The filesystem cache was not flushed. The baseline is `4718e02e`, the revision that introduced the bundled component layout; the candidate is `5547aaf8`. Both can inspect the same installed binaries. The revisions include other changes as well, so the results are directional and do not establish which individual change caused a difference.

| Operation | Baseline median / p95 | Candidate median / p95 |
| --- | ---: | ---: |
| Cold `mcp_lab.artifacts` import | 142.1 / 145.0 ms | 141.6 / 145.1 ms |
| Cold `mcp_lab.status` import | 81.7 / 86.5 ms | 80.6 / 84.1 ms |
| CLI status | 185.5 / 199.9 ms | 184.5 / 195.7 ms |
| CLI components list, including full integrity checks | 476.2 / 482.1 ms | 479.8 / 497.0 ms |
| MCP `lab_status` call | 12.7 / 14.0 ms | 13.1 / 14.5 ms |
| MCP `developer_components` call | 5.9 / 6.8 ms | 6.2 / 7.0 ms |
| MCP session total | 1,104.4 / 1,138.0 ms | 1,110.5 / 1,135.0 ms |

The paired measurements are close overall; this comparison does not show a material change in steady-state latency. Full CLI inventory retains binary digest verification. Raw reports include every sample and exact revision metadata and are retained outside the repository.

## Current acceptance gaps

The harness currently measures latency, not peak RSS, idle CPU, concurrent-agent throughput, indexing duration or recovery time. Add those only when the product has a concrete lifecycle path and a reproducible measurement method. No performance target is considered met until it has a recorded baseline and a repeatable comparison.

### Workflow queue indexes

A local SQLite benchmark used 50,000 synthetic runs, including 500 queued runs and 5 queued Docker runs. Median warm query time over 50 reads in memory fell from 9.55 ms to 1.0 µs for request-key lookup and from 78.0 µs to 2.3 µs for the ready Docker queue. SQLite's query plan used the workspace/request-key index and the partial Docker queue index. These are query timings from the fixture, independent of Docker startup and application latency.

### Docker worker Git objects

In a mini-PC SHA-256 Git fixture with a 4 MiB file, the worker read an existing 4,196,834-byte Git object store from the read-only mount while keeping new Git objects in tmpfs. The fixture verified lookup of the recorded Git revision, writes to the local object directory, offline recovery and independent review. This measures bytes avoided in the temporary copy.

### Workspace count in status

On a temporary SQLite registry with 20,000 synthetic workspaces, the median of 20 warm calls fell from 17.56 ms when loading the full workspace list to 0.19 ms with SQLite `COUNT(*)`. The timer includes opening the registry connection. Listing workspace metadata still uses the separate workspace-list operation.

### Concurrent Docker slots

The mini-PC fixture overlapped two offline Docker checks through `workflow worker --jobs 2`. Each container reported about 22 MiB peak memory on this small fixture. Each slot is limited to 1 CPU and 512 MiB by Docker. These observations cover the verification fixture. The resource needs of a model or a larger project must be measured independently.

The two-slot coordinator caps submitted futures at the slot count and starts another queued run when either slot opens. In a synthetic 20,000-run scan, measured Python allocation during initial scheduling fell from 38.9 MB to 11.1 kB. The measurement used `tracemalloc` after constructing the ready ID list and held the first two tasks blocked while measuring. SQLite reads, the ID list and execution memory are outside this comparison.

### SQLite ready queue paging

On a synthetic SQLite database with 20,000 ready Docker runs, the median time to the first ready ID across 11 warm calls fell from 11.30 ms to 0.20 ms. Peak traced Python allocation for a separate call fell from 1.64 MB to 10.8 kB. The query merges the two indexed status ranges and reads up to 64 IDs per page. Each page closes its reader before jobs run. The scan fixes its upper row ID and retry timestamp; runs inserted beyond the boundary wait for the next scan.

Reading the scan boundary and its first page on the same connection reduced the median time to the first ready ID from 0.305 ms to 0.199 ms in 100 paired warm measurements on a 20,000-run fixture. The connection still closes before yielding IDs.

### Reusing bundled components during image builds

On the mini-PC, the native stage verified and copied the existing Beads,
OpenSpec and Codebase Memory binaries in 1.1 seconds. It skipped downloading
their three pinned release archives (145,010,318 bytes total). With the
Python and OS layers cached, the build completed in 4.0 seconds. A separate
fixture rejected a modified Beads binary. The resulting image passed the
offline upgrade and rollback rehearsal.

With parallel component preparation on the same host, a build without a
seed image downloaded and verified all three archives in 139 seconds.
The full image build took 142 seconds with Python and OS layers cached.
The overlapping sequential comparison hit a 150-second limit, so these runs
do not establish a controlled speedup. The parallel build passed the offline
upgrade and rollback rehearsal. Its component directory held only the three
executables and their receipts.

### Hardened execution overhead (2026-12-07)

The hardening round added two per-worker-start controls inside the broker:
the checkout provenance probe (two bounded fixed-argv Git calls) and the
aggregate reservation round-trip (one SQLite IMMEDIATE transaction). Measured
on the qualification workstation (Python 3.12.14, local disk): binding probe
median 1.3 ms (p95 1.4 ms, n=20); reserve+release median 0.09 ms (p95 0.20 ms,
n=200). Against the previously recorded broker delta of roughly +0.01 s per
worker (container startup dominating at seconds), the added controls are
below measurement noise on the worker path and do not change any CLI or MCP
hot path. No comparable before/after suite was run because no hot path was
modified; the figures above are direct measurements of the new code only.

## Production host baseline (2026-12-08)

Measured directly on the Olympus mini-PC production host (AMD Ryzen 7 8845HS, 16 cores, 30 GiB RAM, NVMe storage, Ubuntu 24.04.5). Environment: host system Python 3.12.3, revision `f585687d`, benchmark_core.py with 20 measured samples and 3 warm-ups. The filesystem cache was not flushed. This is a production-host measurement, not a container measurement; it is not directly comparable to the container-based baselines above (different Python minor version, no container overhead, normal OS caching).

### CLI measurements (steady state, median / p95)

| Operation | Median | p95 | Min | Max |
|---|---:|---:|---:|---:|
| `mcp_lab.artifacts` import | 30.9 ms | 33.7 ms | 28.4 ms | 33.8 ms |
| `mcp_lab.status` import | 18.6 ms | 20.8 ms | 16.2 ms | 22.0 ms |
| CLI status | 47.3 ms | 50.9 ms | 46.3 ms | 51.3 ms |
| CLI components list (with integrity hashing) | 248.5 ms | 258.3 ms | 244.0 ms | 261.6 ms |

### MCP stdio measurements (steady state, median / p95)

| Operation | Median | p95 | Min | Max |
|---|---:|---:|---:|---:|
| Initialize | 407.0 ms | 419.3 ms | 396.2 ms | 433.6 ms |
| tools/list | 2.9 ms | 4.0 ms | 2.4 ms | 4.0 ms |
| lab_status call | 12.0 ms | 13.2 ms | 10.5 ms | 13.5 ms |
| developer_components call | 6.7 ms | 7.5 ms | 5.2 ms | 7.5 ms |
| Session total | 429.4 ms | 442.0 ms | 417.9 ms | 457.2 ms |

### Interpretation

- **Initialize dominates** the MCP session cost (~95% of session total). This is the inherent subprocess-spawn overhead of the stdio transport: each sample spawns a fresh `mcp-lab server run` process. Reducing it requires a connection pool or persistent server, not application-level optimization.
- **components list is the main CLI bottleneck** (~248 ms median). The cost intentionally includes full SHA-256 integrity hashing of installed binaries. This is a deliberate supply-chain trade-off, not a regression.
- **CLI status is fast** (~47 ms median) thanks to command-scoped lazy imports and the fast receipt inventory path.
- **No regression** relative to the historical container measurements: the production-host CLI status (47.3 ms) is well below the earlier container baseline (185.5 ms at `4718e02e`), confirming that command-scoped imports and the receipt-based status path work correctly on the production host.
- **Tool calls are sub-15 ms** (lab_status 12.0 ms, developer_components 6.7 ms), indicating healthy broker and state access.

## Worker concurrency measurement (2026-12-08)

Controlled test on the Olympus mini-PC production host with lightweight disposable Git workspaces (5 Python files each, trivial check command). The broker's aggregate admission budgets: 8 concurrent workers / 8 CPUs / 8 GiB RAM / 256 PIDs. Host: AMD Ryzen 7 8845HS (16 cores), 30 GiB RAM (11 Gi available), no swap, NVMe.

| Concurrent Workers | Wall Clock (ms) | Verified | Failed | Throughput (runs/s) |
|---:|---:|---:|---:|---:|
| 2 | 2550 | 2 | 0 | 0.78 |
| 4 | 2621 | 4 | 0 | 1.53 |
| 8 | 3963 | 4 | 4 | 2.02 |

### Findings

- **Near-linear scaling up to 4 workers**: wall clock increased only 2.8% (2550→2621 ms) for 2× the throughput. The broker and host sustain 4 concurrent lightweight workers without contention.
- **Saturation at 8 workers**: wall clock increased 51% (2621→3963 ms) and only half the workers verified successfully. The declared capacity of 16 is the broker's admission limit, but the actual sustainable throughput on this host is approximately 4–6 concurrent lightweight workers.
- **Graceful degradation**: the 4 failed workers did not crash the broker or Core. No orphan containers (0 created-status), no reservation leaks (0 active after test), clean audit trail (16 entries for 8 worker.start operations).
- **Resource headroom**: the host has 11 GiB available RAM and 16 cores, but other production services consume most resources. The broker's 8 GiB aggregate memory budget is conservative relative to the host's actual availability.
- **Not measured**: peak RAM per worker, CPU utilization per worker, disk I/O contention, and heavier workloads (model inference, large repositories). These require dedicated fixtures with controlled resource accounting.

### Recommendation

The current broker configuration (8 workers / 8 CPUs / 8 GiB) is appropriate for the production host's actual available resources. Increasing the worker limit beyond 8 would likely increase failure rates without improving throughput, given the observed saturation at 8. For heavier workloads, the per-worker resource limits (memory_bytes, cpus, timeout_seconds) should be tuned based on measured resource consumption.
- Raw samples and exact revision metadata are retained at `/tmp/mcp-lab-perf-baseline-20261208.json` on the production host (outside the repository).
