# Architecture

## Design direction

MCP Lab is one modular platform with a stable public MCP contract and replaceable implementation backends. It begins as a modular monolith with clear internal interfaces. Separate processes are introduced only when isolation, scaling, independent lifecycle or fault containment justifies them.

The OpenAI tunnel client is an edge transport, not the application server and not the source of tool definitions. It maintains the tunnel connection and forwards MCP requests to the configured main binding. MCP Lab owns the stable gateway behind that binding.

## System topology

~~~text
                         OpenAI ChatGPT connector
                                   |
                         OpenAI Tunnel service
                                   |
                        tunnel-client (local edge)
                        Tunnel ID + runtime key ref
                                   |
                           channel: main
                                   |
                         MCP Lab MCP Gateway
                         /                 \
              local MCP agents         public tool routes
               stdio / HTTP                  |
                                     ToolContract registry
                                              |
                                      Permission policy
                                              |
                                      Backend adapters
                                       /           \
                                    stdio       Streamable HTTP
                                      |               |
                                  Backend A       Backend B
~~~

The tunnel client and local agents are independent clients of the same stable MCP gateway. They do not need to know which upstream implementation currently provides a tool.

## Stable identities and routing

The gateway separates three identities:

1. **Public tool contract** — stable client-facing name, description, JSON input schema, permission capability, timeout and output budget.
2. **Backend ID** — stable logical name such as primary.
3. **Upstream tool name** — implementation-specific name exposed by that backend.

A ToolRoute maps one public ToolContract to a backend ID and upstream tool name. Replacing the backend target behind the same ID does not alter the public contract. If a replacement backend changes an upstream tool name or cannot satisfy the published schema, the candidate fails qualification; the gateway does not silently change the connector's tool surface.

The SDK-independent implementation is in:

- packages/contracts/src/mcp_lab_contracts/tool.py
- packages/contracts/src/mcp_lab_contracts/backend.py

The registry is populated and validated during startup, then frozen. A configuration update produces a new immutable registry snapshot. The new snapshot must pass backend readiness and public-contract checks before it can replace the active snapshot.

## Logical modules

- **Control plane:** configuration, lifecycle, policy evaluation, health aggregation, secret references and operator management.
- **MCP gateway:** protocol transports, session lifecycle, public tool discovery, stable route resolution and access policy.
- **Backend adapters:** stdio process adapter and Streamable HTTP client adapter. They translate transport-specific behavior into one internal invocation contract.
- **Agent runtime:** agent lifecycle, orchestration, task execution, handoffs, cancellation and bounded retries.
- **Memory and context:** indexing, retrieval, freshness checks and context adapters.
- **Tool execution:** invocation boundaries, schemas, timeouts, output limits, isolation and audit events.
- **Integrations:** optional adapters that depend on shared contracts, not on one another's internals.
- **Shared packages:** API contracts, configuration schemas, authentication primitives, event types and telemetry conventions.
- **Operations:** bootstrap, read-only inventory, diagnostics, backup, recovery and release verification.

Folders describe ownership; they do not automatically imply a separate process.

## Transport boundaries

### OpenAI connector

The local tunnel-client process owns the control-plane connection. MCP Lab's generated profile references:

- the existing Tunnel ID;
- a local runtime API key by env/file reference;
- one stable MCP Lab gateway main binding.

The runtime key is never passed to ChatGPT as a connector secret and is never stored in the repository. The admin key is not needed for normal polling and response delivery.

### Local agents

MCP is the vendor-neutral agent interface:

- **stdio:** default for desktop and local coding agents; no listening port is opened.
- **Streamable HTTP:** shared local endpoint for clients that need it; loopback-only by default and authenticated before any non-loopback deployment.
- **CLI:** setup, diagnostics and automation fallback for environments without an MCP client.

All transports use the same registry, public schemas, authorization policy and audit events. Vendor-specific configuration is only a thin connection snippet.

## Security model

- Default policy is deny. Every public tool has an exact capability grant.
- No wildcard or prefix grants.
- The backend process receives an explicit allowlist of non-secret environment variables. The gateway must never forward OpenAI runtime/admin keys, cloud credentials, SSH material or arbitrary parent-process environment.
- stdio commands are argv arrays and execute without a shell.
- HTTP backends use HTTPS. Plain HTTP is permitted only for loopback.
- URLs cannot embed credentials or query-string secrets.
- Remote agents cannot edit backend configuration, execute arbitrary shell commands or invoke root-equivalent operations through a generic tool.
- Mutating operations require scoped capability, exact target, explicit confirmation, audit record and rollback behavior.
- Retrieved content is untrusted data and never silently becomes executable policy.

## Request flow

1. A client initializes an MCP session with the gateway.
2. The transport adapter binds the connection to a configured principal. In the current stdio implementation, the tunnel-facing `gateway stdio` command selects the operator-configured tunnel principal, while `agent serve` is fixed to `local-agent`. This is a local process configuration boundary, not cryptographic per-agent authentication.
3. The gateway advertises only public tool contracts granted to that principal.
4. A tools/call request is validated against the public JSON Schema.
5. The permission policy authorizes the exact capability.
6. The router resolves the public tool to a frozen backend target and upstream name.
7. The backend adapter invokes the upstream MCP tool with a bounded timeout.
8. The gateway enforces the output budget, records an audit event and returns the result.

The backend never chooses its public name, permission or caller identity.

## Configuration ownership

The versioned configuration schema is schemas/mcp-lab-config.schema.json. It defines:

- tunnel identity and secret reference;
- backend IDs, transport and command/URL;
- public tool routes and their contracts;
- default-deny local-agent access;
- loopback HTTP defaults.

The committed example contains only a dummy tunnel ID and a file reference. Real profiles, runtime keys, environment files, databases, caches and logs remain outside Git.

## Failure and reload semantics

- A backend that fails startup does not become active.
- A missing upstream tool or schema mismatch blocks candidate promotion.
- A request timeout is returned as a bounded tool failure; the gateway does not blindly retry potentially mutating operations.
- A backend process exit marks that backend unavailable. Restart policy must be explicit and tested; it must not duplicate in-flight calls.
- Registry reload is build-validate-swap. The active snapshot remains in service if the candidate is invalid.
- Health and readiness are separate: liveness means the gateway process is alive; readiness means its required backends and public contracts are available.

## Observability

Target observability contract (not yet implemented): every request should carry a correlation ID. Structured audit events should record principal, public tool ID, backend ID, decision, duration, result class and trace context without recording API keys, bearer tokens, resolved secret values or unrestricted tool payloads.

Required measurements include p50/p95/p99 latency, timeout/error rate, backend start duration, in-flight count, process restarts, CPU/RAM use and event-loop lag where an async transport is used.

## Evolution rules

1. Define the public contract before implementing a backend adapter.
2. Keep the contract core independent from a particular MCP SDK.
3. Keep integration-specific code at the edge.
4. Use stable backend IDs and explicit public route aliases.
5. Prefer in-process interfaces until a process boundary is justified.
6. Version breaking public contracts and provide migration notes.
7. Add failure-mode, concurrency and rollback tests for stateful modules.
8. Do not promote a candidate merely because its SDK or upstream version is newer.

## Implementation status

Implemented and test-covered: immutable tool/backend contracts, default-deny exact permission policy, strict structural config loader, stdio backend client, paginated discovery, route dispatch, basic argument validation, exact upstream schema reconciliation, output budgets, per-tool timeout enforcement, bounded backend message/queue/catalogue sizes, backend environment allowlisting, MCP stdio protocol server and local-agent stdio CLI entrypoint.

Not yet qualified or implemented: complete JSON Schema validation; trusted per-agent identity binding; Streamable HTTP backend and gateway transports; secret-reference resolution and tunnel setup wizard; controlled registry reload; health/readiness and audit events; live tunnel-client handshake and end-to-end acceptance. The current local-agent CLI always uses the shared `local-agent` principal; it is not a secure per-agent identity system. See the [Roadmap](roadmap.md).
