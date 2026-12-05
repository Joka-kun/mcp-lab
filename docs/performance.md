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

## Lazy MCP server domain adapters

The canonical MCP server now defers optional domain adapters to the tool handlers that need them:

- Importing `mcp_lab.server`, constructing the server, completing MCP initialize and listing tools do not import the artifact installer, workspace registry or Codebase Memory adapter.
- `developer_components` imports the artifact inventory only when called.
- `workspace_list` and `workspace_register` import the workspace registry only when called.
- `codebase_search` and `codebase_trace` retain their existing lazy Codebase Memory imports.
- `lab_status` loads the artifact inventory and workspace registry when the status snapshot is requested; the lightweight status module itself imports neither at module load time.

A clean-subprocess regression test exercises MCP initialize and `tools/list` and asserts these adapters remain absent from `sys.modules`. Hosted CI and repeatable before/after latency and RSS measurements are required before claiming a performance gain.

## Current acceptance gaps

The harness currently measures latency, not peak RSS, idle CPU, concurrent-agent throughput, indexing duration or recovery time. Add those only when the product has a concrete lifecycle path and a reproducible measurement method. No performance target is considered met until it has a recorded baseline and a repeatable comparison.
