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

## Current acceptance gaps

The harness currently measures latency, not peak RSS, idle CPU, concurrent-agent throughput, indexing duration or recovery time. Add those only when the product has a concrete lifecycle path and a reproducible measurement method. No performance target is considered met until it has a recorded baseline and a repeatable comparison.
