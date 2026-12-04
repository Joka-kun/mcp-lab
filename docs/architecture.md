# Architecture

## Design direction

MCP Lab is a distributable self-hosted product, not an internal-only refactor of the developer's Home Lab. It starts as a modular monolith with clear internal contracts and a minimal Docker Compose deployment. It may run isolated processes where security or fault containment requires them, but they share one product identity, configuration model, dependency policy and release train.

Do not split modules into separate services merely because they have different names. Create a process boundary only for a concrete need: independent scaling, fault containment, security isolation or lifecycle management.

## Logical modules

- **Control plane:** configuration, lifecycle, policy evaluation, health aggregation and operator management.
- **MCP gateway:** transports, server registration, sessions, tool discovery, routing and access policy.
- **Agent runtime:** agent lifecycle, orchestration, task execution, handoffs, cancellation and bounded retries.
- **Memory and context:** indexing, retrieval, freshness checks and context adapters.
- **Tool execution:** invocation boundaries, schemas, timeouts, output limits, isolation and audit events.
- **Integrations:** optional adapters that depend on shared contracts, not on one another's internals.
- **Shared packages:** API contracts, configuration schemas, authentication primitives, event types and telemetry conventions.
- **Operations:** bootstrap, read-only inventory, diagnostics, backup, recovery and release verification.

These are logical boundaries, not a requirement to create eight containers or services.

## Intended single-host deployment

The first release targets one operator and one Linux host. Docker Compose is the default deployment substrate.

The minimal topology is:

1. **MCP Lab core:** one application service that owns the tool registry, authorization and execution path.
2. **Optional OpenAI tunnel connector:** a separately configured client that connects the operator's own ChatGPT tunnel to the core. The core must work without this connector for local MCP clients.
3. **Optional host-operations bridge:** a narrowly scoped helper for tools that genuinely require host access. It is not enabled by default and must not expose arbitrary shell or unrestricted root.
4. **Persistent data:** configuration, application state and backups stored under the selected installation directory unless the operator explicitly chooses another location.

The stdio and Streamable HTTP transports must call the same registry, policy and tool implementation. Do not duplicate tool definitions or allow one transport to bypass authorization.

Do not add PostgreSQL, Redis, Kubernetes, a service mesh or a permanent web dashboard to the default single-user stack without a demonstrated requirement.

## Distribution and portability

A new operator must be able to clone the repository, run the installer, enter their own credentials and start the system without access to the developer's Home Lab.

Never bake in a developer-specific username, home directory, hostname, IP address, LAN subnet, SSH key, Tunnel ID, Runtime API key, router, VPN or service-data path.

The installer and runtime must:

- accept a user-selected project directory;
- keep project-owned config, data and backups there by default;
- generate local secrets with restrictive file permissions;
- use immutable image digests and pinned dependencies for releases;
- check host prerequisites before making changes;
- expose exact health and readiness status;
- provide update, backup, restore and rollback workflows.

The intended command is documented in the product vision and roadmap; it is not implemented yet.

## Host privilege boundary

The MCP core must not run as root by default and must not receive the Docker socket, host root or the operator's home directory as an unrestricted mount.

Tools requiring host administration must go through a separate, narrow permission boundary. Prefer a small allowlisted helper or a restricted upstream component over arbitrary shell execution. Every privileged operation needs:

- an explicit capability and principal;
- validated arguments and path containment;
- a bounded timeout and output limit;
- an audit event that excludes secrets;
- negative authorization tests;
- a documented recovery or rollback behavior.

The helper must be optional and installed only when the operator enables host-management capabilities.

## Cross-cutting contracts

- Configuration is validated at startup and has a documented schema.
- Every tool has a stable ID, input/output schema, permission declaration, timeout and audit policy.
- Every agent task has an owner, lifecycle state, cancellation path and bounded resource budget.
- Every memory/index record identifies its source and revision.
- Every external operation emits structured audit metadata without secrets.
- Health checks distinguish process liveness from dependency readiness.
- Missing optional credentials or dependencies are visible and actionable; tools must not silently disappear or pretend to work.

## Data flow

A request enters through the gateway, is authenticated and policy-checked, then routed to an agent or a directly invoked tool. Tool execution occurs behind an explicit permission boundary. Memory/context is queried through a documented adapter. Results return through the gateway with trace and audit metadata.

Retrieved content is untrusted data and must never silently become executable policy.

## Build versus adopt

- Adopt Docker Compose for single-host deployment; do not build a container orchestrator.
- Adopt the official stable MCP SDK after compatibility qualification.
- Evaluate Docker MCP Gateway and ToolHive for container execution and isolation; do not install both by default or create a nested-gateway design.
- Build only MCP Lab-specific tool contracts, compatibility adapters, installer workflow and host-operation policy where no mature component meets the requirements.
- Treat ContextForge and agentgateway as reference/future options unless scale or federation justifies them.

See [the ready-made solutions review](research/self-hosted-mcp-solutions.md).

## Evolution rules

1. Define the contract before adding a cross-module dependency.
2. Prefer in-process interfaces until a process boundary is justified.
3. Keep integration-specific code at the edge.
4. Make state ownership explicit.
5. Version breaking contracts and provide migration notes.
6. Add failure-mode and rollback tests for stateful modules.
7. Measure the operational and resource cost of every additional service.
