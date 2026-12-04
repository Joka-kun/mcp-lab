# Architecture

## Design direction
MCP Lab starts as a modular monolith with clear internal contracts. It may run isolated processes, but they share one product identity, configuration model, dependency policy and release train.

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

## Cross-cutting contracts
- Configuration is validated at startup and has a documented schema.
- Every tool has a stable ID, input/output schema, permission declaration, timeout and audit policy.
- Every agent task has an owner, lifecycle state, cancellation path and bounded resource budget.
- Every memory/index record identifies its source and revision.
- Every external operation emits structured audit metadata without secrets.
- Health checks distinguish process liveness from dependency readiness.

## Data flow
A request enters through the gateway, is authenticated and policy-checked, then routed to an agent or a directly invoked tool. Tool execution occurs behind an explicit permission boundary. Memory/context is queried through a documented adapter. Results return through the gateway with trace and audit metadata.

Retrieved content is untrusted data and must never silently become executable policy.

## Evolution rules
1. Define the contract before adding a cross-module dependency.
2. Prefer in-process interfaces until a process boundary is justified.
3. Keep integration-specific code at the edge.
4. Make state ownership explicit.
5. Version breaking contracts and provide migration notes.
6. Add failure-mode and rollback tests for stateful modules.
