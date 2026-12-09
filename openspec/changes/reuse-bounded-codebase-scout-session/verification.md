# Verification

Date: 2026-12-09 (mini-PC 192.168.2.100, x86_64)

## Static and unit/MCP checks

- Strict OpenSpec validation passed.
- Python compileall over src, tests and scripts passed.
- Focused Codebase Memory module: 43 tests passed after cancellation/MCP-error cases were added.
- Focused MCP server module: 11 tests passed.
- Full suite on a writable disposable checkout with isolated root/state, Docker socket and Compose plugin: 622 tests, 5 skipped, 0 failures, 0 errors. Container IDs/names before and after the suite were identical; Docker isolation and coordinator fixtures removed their workers and reservations.
- The image's pinned Docker CLI is now placed at /usr/bin/docker, which is within the broker's deliberately restricted /bin:/usr/bin search path.

## Native disposable qualification

- Indexed an archived, disposable copy of the MCP Lab tree using Codebase Memory 0.12.1, then exercised search_graph and trace_path through the new stdio adapter; trace remained navigation-only.
- Modified a covered file after receipt creation. The query failed with the stale-evidence domain error before invoking a native graph tool.
- After request closure, waited five seconds and inspected /proc by exact executable path plus the isolated runtime tree: no Codebase Memory process and no Unix socket remained. Owner-only coordination directories and lock records were present in the disposable runtime and were removed with the disposable container.
- Production registry, receipts and service state were not used by native qualification.

## Same-host request benchmark

Twenty paired warmed observations were gathered on the same disposable workspace. The baseline reproduces the previous status+coverage one-shot and graph one-shot calls; the candidate measures the end-to-end query_graph route.

| Measure | One-shot baseline | Scoped MCP session |
| --- | ---: | ---: |
| p50 latency | 1,538.7 ms | 952.9 ms |
| p95 latency | 1,587.1 ms | 987.8 ms |
| sampled native-process peak RSS | 21.9 MiB | 20.2 MiB |

Median latency decreased 38.1%. RSS was sampled every 1 ms by exact /proc/<pid>/exe identity and is an observed peak, not a hard upper bound.

Systemd had no failed units. The overall host reboot marker remains pending from the earlier D-Bus update; no reboot was performed.
