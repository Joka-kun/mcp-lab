# Independent Clean-Sheet Architecture Review

**Review date:** 2026-12-04
**Status:** architecture baseline selected; source migration and production cutover remain blocked
**Scope:** MCP Lab repository, its current implementation, the existing deployed MCP runtime, tunnel-client behavior, and relevant open-source alternatives.

## Executive decision

The minimum rational design is **one canonical MCP server, the official OpenAI tunnel-client, a small operator CLI, and standard MCP connections for local agents**.

A second custom MCP gateway is not justified by the requirements verified so far. The current tunnel-client already connects ChatGPT to a local MCP server over stdio or Streamable HTTP. The existing deployed runtime already exposes the same tool implementation over stdio and Streamable HTTP. Adding another gateway duplicates protocol handling, transport lifecycle, tool routing, configuration, and failure handling.

The custom gateway in PR #1 remains a useful experiment, but it is not the recommended production architecture and must not be merged or deployed as-is.

A gateway/facade becomes justified only if a real requirement is confirmed for either:

1. preserving an identical public tool catalogue while replacing implementations that expose different names or schemas; or
2. aggregating multiple MCP servers concurrently into one client-facing catalogue.

Neither requirement has been established as a user requirement. The earlier ADR that made both properties mandatory was an architectural assumption, not evidence.

## 1. Reconstructed requirements

The requirements supported by the user's instructions and prior decisions are:

- One unified product and repository; do not split the solution into separate project repositories.
- Connect ChatGPT through the official OpenAI Tunnel.
- Keep setup to the Tunnel ID and Runtime API Key. Do not require an Organization ID, manually assembled HTTP headers, or an Admin API Key for normal runtime operation.
- Keep the existing current-account tunnel profile and the older profile isolated; do not overwrite the older profile or introduce port conflicts.
- Allow MCP-compatible local agents to connect without implementing a separate server for every agent vendor.
- Make the MCP server replaceable without rebuilding the OpenAI tunnel integration.
- Prefer existing, maintained protocol and transport implementations over a hand-written MCP stack.
- Preserve production behavior until a candidate has passed independent tests and has a rollback plan.

The following are **not currently established requirements**:

- an identical public tool catalogue across completely different MCP server implementations;
- simultaneous federation of many independent MCP servers;
- multi-tenant or multi-cluster operation;
- a separate agent orchestration service;
- a separate memory service;
- a separate generic tool-execution service;
- a database, Redis, message broker, web administration UI, or Kubernetes deployment.

These capabilities must not shape the MVP unless a concrete use case demonstrates their necessity.

## 2. Primary evidence inspected

### MCP Lab repository

- At the start of the review, PR #1 was Draft, 70 commits ahead of main and changed 33 files. The review and SDK POC now bring it to 76 commits and 39 changed files.
- The branch tree contained 68 files at review start and 74 files after the report, ADR and isolated SDK POC were added.
- CI run #47 passed 75 unit tests, manifest checks, Python compilation, workflow YAML checks and diff checks on the pre-review documentation HEAD.
- CI run #48 passed the same checks and 75 unit tests on review documentation commit 88d24a1.
- Secret scan run #120 passed on review documentation commit 88d24a1.
- The current pyproject has no runtime dependencies and sets package=false. There is no uv.lock.
- Five planned areas contain only a README placeholder: config, observability, agent runtime, memory, and tool execution.
- The current example configuration defines one public route. It does not contain a mapping for the existing 42-tool runtime.
- The project has a structural configuration loader, a hand-written MCP stdio client/server, a route registry and an operator CLI. It does not yet have a working tunnel onboarding path or a Streamable HTTP adapter.

### Existing deployed runtime

- The source server.py and the deployed server.py were read independently. Their SHA-256 values match exactly: bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286.
- The runtime has 38 registrar entries. The accepted smoke contract expects 42 tools when the required artifact environment is present; 41 can be exposed when that environment is absent.
- The same runtime implementation is served through stdio and a separate loopback-only Streamable HTTP gateway.
- The production dependency baseline records Python 3.12 and MCP Python SDK 1.30.0. MCP SDK 2.3.0 is a candidate, not a production upgrade.
- The HTTP gateway source is a custom wrapper around the SDK's Streamable HTTP app. It requires a bearer token and binds to loopback.
- The deployment manifest records installed system service artifacts. It does not, by itself, prove that every service is active at this moment.
- Historical operational evidence dated 2026-12-01 records a successful 42-tool HTTP self-check and active/enabled service checks. A fresh live systemd status was not available through the read-only tools used in this review; therefore current service state is not marked PASS.

### Source admission state

The candidate source root is not yet accepted for import. Its Git status reports modified documentation and untracked files; the full marker audit is not exhaustive and the canonical-root status remains candidate/review-required. No source files were copied, moved, staged, deleted or modified during this review.

## 3. Findings in the current MCP Lab implementation

| Severity | Finding | Consequence |
|---|---|---|
| P0 | The configuration accepts Streamable HTTP transports and HTTP settings, but the CLI only starts stdio and explicitly rejects an HTTP backend. | The declared configuration contract is broader than the executable product. |
| P0 | Tunnel ID and runtime-key reference are parsed and stored, but are not resolved, passed to tunnel-client, or used to create a native profile. | The current setup path does not actually connect ChatGPT. |
| P0 | The gateway example exposes one route and has no 42-tool production contract map. | It cannot replace the existing runtime without losing most of the current tool surface. |
| P1 | The hand-written server supports protocol versions 2025-06-18, 2025-03-26 and 2024-11-05, but does not implement the modern server/discover path. | Compatibility with the current tunnel-client and newer MCP clients is unproven. |
| P1 | The custom JSON Schema validator implements only a subset. Schema registration checks that property types are strings, but does not fully validate JSON Schema; invocation validation ignores constraints such as pattern, format, uniqueItems, oneOf and other unsupported keywords. | A schema may appear to impose a constraint that the runtime does not enforce. |
| P1 | Public tool timeouts permit up to 300 seconds, while the hosted tunnel service has a 120-second absolute request deadline. | A backend may continue working after the hosted request has already expired. |
| P1 | The stdio server processes one request at a time; the backend client serializes requests and has no complete cancellation or restart supervisor. | Concurrency, cancellation and recovery behavior are not qualified. |
| P1 | Environment allowlisting is not process sandboxing. Backend processes run with the gateway process's OS identity and filesystem/network permissions. | A configured backend is trusted executable code, not an isolated plugin. |
| P1 | No test exercises the real tunnel-client, a real MCP SDK client, the existing production tool catalogue, or a full end-to-end connector session. | The 75 unit tests do not establish deployment compatibility. |
| P2 | The control-plane directory currently contains a CLI, not a network control-plane service. | Names imply more infrastructure than exists. |
| P2 | Empty service/package placeholders and the broad agent/memory/tool-execution product description create future architecture commitments without implemented behavior. | More modules are being planned than current requirements justify. |
| P2 | The component lock mixes runtime components with developer tools and leaves SPDX license review pending for entries. | Runtime and development-environment ownership are not cleanly separated. |

### Additional hardening findings in the existing HTTP wrapper

The current loopback HTTP wrapper has three issues to address before it is treated as a reusable hardened transport:

- It buffers the complete POST body without a maximum size.
- It hashes the presented and expected bearer values, then compares digests with ordinary equality. That is not a guaranteed constant-time comparison; use hmac.compare_digest.
- Its JSON-RPC batch rejection loop assumes every batch frame is a mapping after the initial filter. A mixed batch containing a non-object frame can raise an exception.

These findings are recorded for a future, source-admitted change. The production wrapper was not modified.

## 4. Clean-sheet architecture options

| Option | Complexity | Fit | Decision |
|---|---:|---|---|
| Keep and complete the custom gateway | High | Provides stable public contracts, but adds a second protocol stack and still needs HTTP, identity, lifecycle and parity work. | Do not use as the default. Retain PR #1 as a prototype. |
| Direct tunnel-client binding to one canonical MCP server | Low | Meets the verified ChatGPT and local-agent requirements with standard transports. | **Recommended baseline.** |
| Thin SDK-based facade | Medium | Useful only if stable public names/schemas across backend replacement or multi-server aggregation becomes a confirmed requirement. | Conditional extension. |
| IBM ContextForge | Very high | Full registry, federation, governance, UI, plugins, database, Redis and multi-cluster capabilities. | Overkill for the current single-owner deployment. |
| MCPJungle | Medium/high | One endpoint and multi-server registry, with Docker-based deployment and management features. | Consider only if multi-server aggregation becomes necessary. |
| Supergateway or mcp-proxy | Low/medium | Transport bridges between stdio and HTTP/SSE. | Redundant for the tunnel path because tunnel-client already supports stdio and Streamable HTTP. |

## 5. Build vs. buy

### Adopt

- **OpenAI tunnel-client** — use it for tunnel authentication, polling, response delivery, channel routing, transport binding, health and diagnostics. Do not implement the OpenAI tunnel protocol in MCP Lab.
- **Official MCP Python SDK** — use it for MCP server/client protocol behavior, standard transports, schema generation, request lifecycle and cancellation. The current v2.3.0 release is a candidate for an isolated qualification environment; do not upgrade the production runtime as part of this review.
- **JSON Schema validation** — use a maintained validator such as jsonschema rather than expanding the current hand-written subset. The existing runtime dependency baseline already contains jsonschema 4.26.0.

### Evaluate but do not adopt now

- [IBM ContextForge](https://github.com/IBM/mcp-context-forge) is a mature, broad gateway with REST/gRPC/A2A federation, plugins, UI, observability, database and Redis-backed capabilities. Its scope and operational footprint are far beyond the verified requirements.
- [MCPJungle](https://github.com/mcpjungle/MCPJungle) is a more focused multi-server gateway, but still introduces a dedicated gateway and Docker-based operational layer.
- [Supergateway](https://github.com/supercorp-ai/supergateway) and [mcp-proxy](https://github.com/sparfenyuk/mcp-proxy) solve transport bridging, which the official tunnel-client already supports for the ChatGPT path.
- [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) provides the protocol boundary. If a facade is later justified, use its Client and Server APIs rather than hand-writing JSON-RPC.

## 6. Isolated official SDK v2 proof of concept

The isolated POC under experiments/sdk-v2-poc passed its protocol checks in CI #50:

- In-process Client-to-MCPServer.
- stdio Client launching a real server subprocess.
- Streamable HTTP Client connecting to a loopback server.
- Modern protocol negotiation: 2026-07-28.
- Tool discovery, generated input schema and tool calls.

This confirms that official MCP SDK 2.3.0 can replace the prototype's hand-written protocol client/server for these transport paths. It does **not** prove compatibility with the existing 42-tool runtime, the live OpenAI tunnel, authentication, performance under load or production deployment.

CI #50 passed all 75 existing unit tests and the SDK POC, then correctly failed the newly effective full-PR diff check on three trailing-whitespace lines in this report and the Roadmap. Those lines were removed. CI #52 and the subsequent CI #53 both passed all 75 tests, the SDK POC, pip dependency check, compilation, workflow YAML validation and the full-PR diff check. Secret scan #130 passed on current documentation commit ca230f2.

## 6. Recommended target architecture

~~~text
ChatGPT
   |
OpenAI Tunnel service
   |
official tunnel-client
   |  main channel / stdio
   v
one canonical MCP Lab server
   |
tool modules and shared application logic
   ^
   |
local MCP agents (stdio or loopback Streamable HTTP)

mcp-lab CLI -> tunnel-client init / doctor / run, config validation,
               local-agent connection snippets, diagnostics and rollback
~~~

Rules:

1. The MCP server is the product runtime and the source of the tool catalogue.
2. The tunnel-client is the only OpenAI tunnel implementation.
3. Local agents connect directly to the same MCP server through standard MCP transports.
4. There is no separate gateway process by default.
5. There is no database, Redis, broker, container orchestrator or agent-runtime service in the MVP.
6. Memory, orchestration, observability and tool-execution modules are introduced only when a real feature requires them; folders alone do not justify services.
7. The operator CLI is a thin wrapper around official tunnel-client commands and validated local configuration. It must not recreate tunnel authentication or transport behavior.
8. The runtime key remains a local env/file secret reference. The stdio ChatGPT binding needs no manually assembled HTTP headers.
9. The current account profile remains separate from the older profile. No profile, service, port or router change is part of this review.
10. Replacing the server means changing the local MCP binding behind the existing tunnel. The Tunnel ID, Runtime API Key and ChatGPT connector remain stable. The tool catalogue may change with the server unless a stable facade is later justified.

### Conditional facade

If a concrete requirement emerges for stable tool names/schemas across incompatible backends or concurrent multi-server federation, add one thin SDK-based facade. Keep it in the same process until a process boundary is justified. Use the official SDK client for upstream connections, official SDK server for the public interface, jsonschema for contract validation, and contract tests for every backend. Do not revive the current raw JSON-RPC stack by default.

## 7. Migration sequence

1. Keep PR #1 Draft. Do not merge or deploy the custom gateway prototype.
2. Complete a read-only source inventory and exact admission manifest for the existing runtime. Resolve canonical source root, dirty/untracked files, licenses, dependency list, tests and hashes before copying anything.
3. Build an isolated MCP SDK v2.3.0 proof of concept. Compare it with the currently deployed v1.30.0 runtime using the same read-only tool contract. Production stays on its current version.
4. Integrate the minimum required server code into the unified MCP Lab repository through exact, reviewed source admission. Leave the original source untouched until acceptance.
5. Make the CLI call official tunnel-client init/doctor/run. Accept only Tunnel ID and Runtime API Key for normal onboarding; no Organization ID, manual headers or Admin API Key.
6. Test local agents directly against the same MCP server over stdio and loopback Streamable HTTP.
7. Only if the conditional facade requirement is confirmed, build and test the thin SDK-based facade.
8. Prepare a separate production migration with exact profile/service hashes, backup, health checks, tool-catalogue parity, rollback trigger and explicit owner approval.

## 8. Independent acceptance evidence

A design is accepted only when evidence external to the author and reviewer demonstrates:

- Official tunnel-client doctor succeeds for the isolated candidate profile.
- The real MCP handshake, discovery and a read-only tool call succeed through the tunnel.
- The approved tool catalogue matches the expected names and schemas over stdio and Streamable HTTP.
- At least two independent MCP clients can connect without vendor-specific server code.
- Concurrency tests at 1, 2, 4 and 8 clients record p50/p95/p99 latency, timeout/error rate, CPU and RSS.
- Failure injection covers server exit, backend exit, timeout, cancellation, reconnect and rollback.
- Secret scanning and dependency/license checks pass on the exact candidate commit.
- The rollback restores the previous known-good runtime and tunnel profile without relying on the new implementation.

Until those checks exist, status is NOT QUALIFIED, not PASS.
