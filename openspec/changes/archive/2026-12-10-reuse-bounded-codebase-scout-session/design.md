# Design

## Context

See `proposal.md` for measured motivation. The current Codebase Memory adapter validates the registered workspace, component integrity, receipt and Git revision in MCP Lab, then starts one one-shot process for `check_index_coverage` and a second for `search_graph` or `trace_path`. The native component supports Scout MCP over stdio, and the MCP SDK is present in the deployed MCP Lab environment. A disposable 257-file clone confirmed that one Scout session can call coverage and graph tools in sequence; warm tool-call pairs had a 34 ms p50 after a 557 ms session startup. A long-lived test session also showed that idle daemon cleanup must be treated as part of the lifecycle.

## Goals / Non-Goals

**Goals:**

- Use one native Scout MCP process for the coverage check and graph operation in one `codebase_search` or `codebase_trace` request.
- Preserve the exact registered workspace, pinned binary, Scout profile, fresh receipt, full installation evidence and Git/coverage checks.
- Reuse the official MCP stdio client and close the scoped session on every return path.
- Bound initialization, tool calls, output and native process cleanup; do not leave an idle worker or daemon when no other native client is active.
- Keep existing MCP tool names, arguments, validation rules, result shape, and error domain.

**Non-Goals:**

- Keep a Scout session or Codebase Memory daemon alive between MCP Lab requests.
- Add a connection pool, public tools, settings, database state, component version, watcher, or background service.
- Cache binary integrity, Git, receipt, or coverage checks across requests.
- Weaken path, freshness, output, process or timeout checks to improve latency.

## Decisions

1. **One request-scoped Scout session.** Start one stdio MCP session after workspace and installation validation. Call `check_index_coverage`, validate its structured response with the existing strict rules, then call exactly one requested graph tool. Close the session before returning. This replaces two separate one-shot invocations while keeping query state isolated between requests.
2. **Use the existing MCP SDK.** Use the bundled `mcp.client.stdio` transport and `ClientSession` rather than implementing JSON-RPC framing, selectors, or a new subprocess supervisor. The executable, arguments, cwd, environment allowlist and operation limits remain MCP Lab-owned and fixed.
3. **Keep the freshness gate authoritative.** Resolve the registered workspace and verify its installation receipt, binary digest, Git HEAD and clean-tree hash in MCP Lab. Confirm the requested paths are recorded in the verified receipt. The native `check_index_coverage` call remains mandatory immediately before the graph query; any incomplete response or tool error fails closed.
4. **Preserve response validation.** Decode the MCP result envelope, enforce the existing per-stream-equivalent output ceiling on the bounded response, and pass native rows through the existing path allowlist and pagination checks. Do not retry through the old one-shot calls after a Scout-session failure.
5. **Bound lifecycle and concurrency.** Put MCP initialization and every tool call under finite deadlines. Let the stdio context own transport shutdown and child reaping, then verify the component process exits and no runtime socket remains after a bounded cleanup grace. The native runtime may retain owner-only lock records, but no daemon process is kept warm after the request.

## Risks / Trade-offs

- **SDK transport may surface errors differently from the one-shot JSON envelope** → map `CallToolResult` structured/content fields into the existing domain errors and add negative-path tests before rollout.
- **A native daemon may be shared with another active client** → close this request's session, allow the upstream daemon to remain only while another client is connected, and verify daemon/socket exit after all isolated clients close.
- **A single MCP session can retain more native memory than two short calls** → scope it to a single request; compare full request peak RSS as well as latency on the deployment host.
- **The SDK may buffer a large result before MCP Lab checks its size** → keep native result limits small (`limit <= 50`, at most eight coverage paths), validate encoded response size, and test oversized output handling.
- **The current timing sample is host-specific** → keep it as evidence, not an SLO; compare before/after on the same host and checkout.

## Migration Plan

No persistent state or configuration migration is needed. Implement behind the existing `codebase_search` and `codebase_trace` routes, run unit/MCP tests and a disposable native qualification, compare latency and memory against the current one-shot baseline, then rebuild and deploy only the MCP Lab Core image with the existing backup/rollback process. If qualification fails, revert the adapter change; the native component and production Codebase Memory receipts remain untouched.

## Open Questions

None. The change intentionally uses one request-scoped session and no cross-request cache.

## Catalog Git ownership

Base `1b58130`. Scout preflight uses the catalog's exact worktree trust rule when the registered root is an ordinary Git repository inside the configured catalog. Git still checks the exact revision and working-tree cleanliness.
