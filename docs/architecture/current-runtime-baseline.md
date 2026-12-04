# Current runtime baseline

**Snapshot date:** 2026-12-04  
**Purpose:** record verified integration constraints before consolidating implementation.

## Runtime shape and source of truth

- The canonical MCP runtime source is a FastMCP server module maintained in the existing source tree. Deployment stages this source into a generated runtime directory; do not edit the deployed copy in place.
- Systemd units, the privileged helper and its policy/configuration have a separate source area. Installed system files are generated artifacts, not the source of truth.
- The service-data directory is not the application source root.
- Production uses Python 3.12 and MCP Python SDK v1.30.0.
- The core runtime is served through **two transports**: the existing stdio tunnel and a separate Streamable HTTP gateway. Both load the same runtime module; the gateway does not duplicate tool logic.
- The HTTP gateway is loopback-only (127.0.0.1:8808), requires a bearer token, validates Host/Origin and applies a method guard intended to match stdio behavior. Secret values and private host credentials are never stored in this repository.

## Tool-surface count

The source registry currently declares 38 registrar entries; individual registrars may expose zero or multiple tools depending on configuration. The accepted smoke contract expects **42 tools** when the artifact environment is configured. The HTTP health gate reports **41** when the artifact environment variables are absent. This is an environment-dependent surface, not proof of a missing tool.

Use the live tools/list response and the exact runtime environment as the authority. Do not copy stale catalogue counts into the platform design. The smoke harness checks initialize, tools/list, unknown-method handling, ping/session survival, a real read-only health call, unknown-tool handling, unknown-notification handling, clean exit and log hygiene. This is a valuable compatibility gate, not full feature coverage.

## Transport and contract observations

- The HTTP gateway imports the same FastMCP runtime and calls its Streamable HTTP app builder.
- It currently obtains the allowed-method set through a private runtime helper. This creates a fragile internal coupling between transport and runtime.
- MCP Lab should define a stable, explicit method/tool registry and permission contract that both transports consume. Do not duplicate tool definitions or rely on undocumented SDK internals.
- The current runtime has synchronous tool handlers and a shared subprocess helper using blocking subprocess execution. This is a measurable optimization target, not proof of the concurrency root cause.

## Concurrency finding

Concurrent read-only MCP calls have produced initialization/remote-response failures, while sequential calls succeeded in the same observation window. The failure is confirmed; its root cause is not.

Possible contributors include event-loop blocking in synchronous handlers, protocol/session negotiation races and tunnel reconnect behavior. None is proven.

Required investigation:

1. Reproduce with a raw MCP client against the same stdio process.
2. Separate initialize/session negotiation from tool-call concurrency.
3. Measure handler duration, subprocess duration and event-loop lag.
4. Compare bounded worker-thread offload for blocking handlers against current behavior.
5. Test cancellation, timeout, reconnect and duplicate-response handling.
6. Compare both transports using the same read-only tool contract.
7. Only then compare an isolated SDK v2 candidate.

Do not treat an SDK major upgrade as an automatic fix for transport or session failures.

## MCP Lab target architecture

The existing runtime remains the verified production source during the migration. MCP Lab is being built as a stable gateway in front of replaceable MCP backends.

- OpenAI tunnel-client will bind its main channel to one MCP Lab gateway process.
- Local agents will use the same public gateway over stdio or loopback-only Streamable HTTP.
- The gateway will own public tool names, schemas, permissions and audit policy.
- A stable backend ID maps those public tools to the selected upstream server and its private tool names.
- Backend replacement changes the implementation target, not the Tunnel ID, Runtime API Key reference or ChatGPT connector.
- The gateway must not forward the tunnel runtime key or other secret-bearing parent environment variables into a backend process.

The SDK-independent backend and route contracts, strict structural runtime config loader, stdio backend client, route-dispatch path, MCP stdio protocol server and local-agent stdio CLI entrypoint are implemented and covered by tests using a deterministic fake MCP server. The client performs protocol negotiation, paginated tools/list and tools/call; the gateway checks exact permissions, basic public input validation, upstream schema compatibility and output budgets. Each public tool's timeout is enforced at the backend call boundary. Backend stdout messages are limited to 4 MiB, the response queue to 32 messages and discovered catalogues to 10,000 tools. The backend process receives only PATH plus explicit non-secret environment allowlist entries, and is terminated after a timeout or protocol violation.

The current implementation is a test-covered stdio slice, not a qualified production gateway. Streamable HTTP backend/gateway adapters, trusted per-agent identity binding, runtime secret-reference resolution, secure tunnel setup wizard, controlled reload, health/audit contracts and live tunnel-client acceptance remain open. The local-agent CLI is pinned to one shared least-privileged principal; this does not provide per-agent authentication. Documentation and unit tests do not substitute for a real tunnel handshake or a controlled migration.

## Version and compatibility boundary

- Production MCP SDK remains v1.30.0.
- MCP SDK v2.3.0 is a candidate only.
- The candidate target is an isolated Python 3.12.16 environment.
- Acceptance requires dependency/import checks and the existing 42-tool read-only stdio contract.
- The installed tunnel client is v0.0.20+c2144b0904980bcbae2636cdca4f4167e9818e0b; v0.0.22 is the latest stable upstream release and is recorded as a candidate. Do not restart or replace the active system-scope tunnel until an isolated profile passes doctor, transport and rollback checks.
- OpenSpec v2.3.0 is active with broader regression and selector-rollback gates still open. uv v0.13.12 is active.
- No production lockfile, virtual environment, source file, tunnel profile or running service changes until a separate migration is reviewed and approved.

See [the component lock](../../versions/stack.lock.json) and [compatibility matrix](../../versions/compatibility.json).

## Security and operations constraints

- User-scoped and privileged file operations are separate authorization domains. They must not be merged into a confused-deputy API.
- The owner-enrolled host execution path is effectively root-equivalent and is excluded from generic development automation.
- No generic shell, arbitrary Docker command, arbitrary path access or unrestricted production deploy is part of MCP Lab's design.
- Keep the existing system-scope tunnel, both active transports and production runtime untouched during source inventory and candidate testing.
- A source release that changes the active MCP server requires backup, exact source/artifact hashes, protocol and tool-contract tests, an explicit cutover plan and a tested rollback path.

## First optimization target

Build the tool contract and default-deny permission boundary independently of the SDK. Then implement one read-only vertical slice and expose it through both transports. Benchmark 1, 2, 4 and 8 concurrent clients with p50/p95/p99 latency, timeout/error rate, CPU/RAM use, handler duration and event-loop lag before changing the existing runtime.
