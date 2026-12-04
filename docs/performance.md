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

### Before lazy server imports — PR #28, CI run 47448600295

| Operation | Median | p95 |
|---|---:|---:|
| CLI status | 729.7 ms | 730.5 ms |
| CLI components list | 1,130.1 ms | 1,131.4 ms |
| MCP initialize | 668.6 ms | 673.3 ms |
| MCP tools/list | 2.39 ms | 2.42 ms |
| MCP lab_status call | 8.02 ms | 8.44 ms |
| MCP session total | 680.7 ms | 685.0 ms |

### After lazy server imports — PR #29, CI run 47449312407

| Operation | Median | p95 |
|---|---:|---:|
| CLI status | 86.0 ms | 90.8 ms |
| CLI components list | 489.1 ms | 489.9 ms |
| MCP initialize | 714.8 ms | 725.6 ms |
| MCP tools/list | 2.58 ms | 2.58 ms |
| MCP lab_status call | 8.53 ms | 8.54 ms |
| MCP session total | 727.2 ms | 737.8 ms |

### Interpretation

- CLI status improved by approximately 88.2%; components list improved by approximately 56.7%.
- The CLI now imports the lightweight status module rather than loading MCP SDK transport and schema code for commands that do not start a server.
- MCP server initialization did not improve; it still has to load the MCP SDK. The higher observed value in the second run is not attributed to the change.
- Individual MCP tool-call latency stayed in the same single-digit-millisecond range.
- The sample count is intentionally small for CI smoke validation. Repeat on a controlled reference host before setting targets or accepting small differences as regressions.

## Current acceptance gaps

The harness currently measures latency, not peak RSS, idle CPU, concurrent-agent throughput, indexing duration or recovery time. Add those only when the product has a concrete lifecycle path and a reproducible measurement method. No performance target is considered met until it has a recorded baseline and a repeatable comparison.
