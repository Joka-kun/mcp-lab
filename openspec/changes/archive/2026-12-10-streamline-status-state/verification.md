# Verification

Date 2026-12-10. Base `b58736afb0fccd1a34828903175e12c1410b4fb932b20ff98b7658db37f184ce`.

- OpenSpec 2.3.0 strict validation passed before the source change using a registered workspace in an isolated registry.
- The status fixture counts a workspace, queued and running rows with and without a worker image, and excludes terminal rows. The unavailable-state fixture returns zero workspaces and unknown queue counts. The query opens the existing state connection under its maintenance barrier and uses one SQL statement for all three counts.
- Focused status, state, CLI and MCP suites passed 87 tests. Full discovery on the disposable candidate checkout with Python 3.12.16 and local Docker ran 622 tests, including two skips, with zero failures or errors. The coordinator verified three real worker runs and the Docker isolation check passed 12 properties. The test process emitted resource warnings for open file handles.

## Paired local benchmark

One isolated SQLite database with 100,000 terminal runs (each carrying roughly 250 bytes of fixture data), three queued runs and two running runs. Both revisions read the same database and component manifest. Six rounds alternated baseline and candidate order with a fixed seed. Each fresh process warmed both paths, then measured 50 observations per path using `perf_counter_ns`. Both versions returned identical counts.

| Path | Baseline p50 / p95 | Candidate p50 / p95 |
| --- | ---: | ---: |
| Registry counts | 12.317 / 14.135 ms | 6.950 / 8.160 ms |
| Complete warmed status snapshot | 13.152 / 15.490 ms | 7.747 / 9.013 ms |

These are local synthetic timings. The production container was checked separately at its existing build `d4671166`.
