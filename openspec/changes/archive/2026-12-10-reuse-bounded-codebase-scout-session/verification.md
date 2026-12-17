# Verification

Date: 2026-12-09 (deployment host, x86_64)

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


## Core-only rollout acceptance

- On 2026-12-09, `scripts/compose-update.sh --confirm` deployed only `mcp-lab-live-mcp-1`; `--include-broker` was not used. Deployed image ID: `sha256:5bdfeade8718e75a96173eff551f5e336602e748142047430495f3a64c485cdb`. Runtime reports build SHA `d4671166be26d487ff1594f2447020e136094affcc1f243323f9305891cb8d8f`, matching the exact source commit.
- Pre-update backup was verified by the update acceptance path at `/var/lib/mcp-lab/.state/upgrade-backup-20261209T041552102007129Z`. The rollback tag remains on baseline `sha256:bfb0f4a00b115615bf9f88729c6de781ce35e90b27dbe714ce7e1aa563fc0b0c`.
- Post-update `mcp-lab status`: core/state ready; 2 workspaces; 0 queued and 0 running workflows; worker capacity 8; build SHA matches. Beads 1.3.4, OpenSpec 2.3.0 and Codebase Memory 0.12.1 are healthy. Docker CLI resolution through `os.defpath` returns `/bin/docker`; `systemctl --failed` is empty.
- Read-only MCP stdio protocol initialize, tools/list and tools/call `lab_status` succeeded. The server exposed 14 tools including `codebase_search`, `codebase_trace`, and `lab_status`; returned runtime identity matches the deployed image.
- The full host service inventory showed FCC catalog sync running/healthy and another service running; no other services were recreated by this rollout. Gemini was left untouched.
- The local System_Optimization Roadmap and session log record the deployed identity, health, backup and rollback evidence. The source checkout was clean at commit `d4671166be26d487ff1594f2447020e136094affcc1f243323f9305891cb8d8f` before this acceptance artifact update.

## 2026-12-10 catalog ownership regression

- An isolated deployment host container ran the real Codebase Memory binary against a registered, host-owned Git checkout mounted read-only. The adapter verified the indexed HEAD and file coverage, and the MCP search found the fixture symbol. Native Git required a protected file with exact worktree and Git-directory exceptions. Command-scoped trust alone did not reach the native Git subprocess.
- 53 focused Scout and project tests passed on the final adapter code. The coordinator and isolation qualification passed separately on the local Docker host, including all 12 isolation properties.
- Core-only rollout from `10efa946` passed upgrade and rollback rehearsal. Live image is `sha256:bb2bb5354ded59cddc9e2ec264e9d27fbfd38b2c804ff3e99547b9a674f8f57a`. The update retained `mcp-lab:rollback` and verified state backup `/var/lib/mcp-lab/.state/upgrade-backup-20261210T140607839988576Z`. The broker stayed active and Core and State were ready with 8 available slots.
- On the registered `Home_Music/upstream` project, the live adapter indexed `9d10bf3bd7182fe8f522f6553afbb6a68a979f97` and returned a fresh receipt for `embedder/app/geometry.py`. The saved MCP connection found `facets` in that file. The operator independently confirmed hosted ChatGPT acceptance on 2026-12-10. The `codebase_search` call returned one result, `embedder.app.geometry.facets` at lines 133–166, with verified file coverage and no errors.
