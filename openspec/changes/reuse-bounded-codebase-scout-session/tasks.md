# Tasks

## 1. Request-scoped Scout adapter

- [x] 1.1 Add strict MCP result decoding and a reusable coverage-response validator; verify exact-path, malformed-row, incomplete-metadata and MCP-error unit cases.
- [x] 1.2 Add one request-scoped Scout stdio session using the pinned executable, selected workspace cwd, allowed-root environment and finite initialization/tool deadlines; verify session close and child cleanup on success and exception.
- [x] 1.3 Route both `search_graph` and `trace_path` through one session per request while preserving registered-root, binary integrity, receipt, Git freshness, coverage, output-size and response-path validation; verify existing domain errors and response schema.
- [x] 1.4 Add focused tests for stale/tampered evidence, coverage failure preventing graph calls, structured and textual MCP results, output limits, tool timeouts, cancellation, and cleanup of the scoped child/isolated daemon/socket; run the Codebase Memory and server test modules.

## 2. Native qualification and rollout

- [x] 2.1 Run strict OpenSpec validation and the full unit/MCP suite on the exact branch head; record the verification result in this change.
- [x] 2.2 On a disposable clone, run native search and trace through the new adapter and verify success, stale rejection, bounded failure cleanup, and no scoped child/daemon/socket after the cleanup grace when no other native client is active.
- [x] 2.3 Compare the current one-shot baseline and the new end-to-end request on the same host/workspace; record p50/p95 latency and peak RSS, require at least 30% lower median latency, and verify production registry and service state are unchanged.
- [x] 2.4 Build and deploy only the MCP Lab Core candidate using the established state-backup, health-check and rollback-image procedure; verify build SHA, component inventory, MCP tools, queue state and failed systemd units.
- [x] 2.5 Update the Roadmap and session evidence, commit the implementation and artifacts, and verify the exact deployed build identity and clean source checkout.

## 3. Catalog Git ownership

- [x] Apply exact catalog trust to Scout Git preflight for registered roots. Preserve clean-tree and revision guards.
- [ ] Verify rollout and a fresh index for a registered clean catalog project.
